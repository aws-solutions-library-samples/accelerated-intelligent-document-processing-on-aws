---
title: "Decision Model: Strands Decider"
description: "Builds and deploys a decision model for section classification and extraction confidence"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Decision Model: Strands Decider

The **Decision Model: Strands Decider** extension is an installable
[Feature Platform](../feature-platform.md) extension that deploys a
[decision model](../decision-models.md) in your account for the pipeline to call.
A decision model picks between options and returns a probability for each one, so
section classification and extraction confidence can use it in place of an LLM.

Installing it:

1. deploys the [Strands Decider](https://github.com/strands-labs/strands-decider)'s
   AWS Lambda image as the Lambda function `GENAIIDP-decider`, with a `live` alias.
   The image is built when you publish the solution from source, from a pinned
   source commit and a pinned model commit; the stack you install builds
   nothing (see [How the image is built](#how-the-image-is-built));
2. adds a configuration profile named `decision-model-decider` that selects the
   function for section classification.

A stack without the extension installed is unchanged, and installing it does not
change the active configuration: the new profile is inactive until an admin
activates it.

## Install

The extension is listed in the **Extensions** catalog (**Browse catalog**). Choose
**Install** and create the stack the console opens. Nothing is built during the
install: the stack's functions pull the image the publish built, pinned by its
digest, from the extension's own ECR repository. The project's release publish builds
this image (see [How the image is built](#how-the-image-is-built)) and uploads it with
the release's other images. A publish run with `IDP_SKIP_DOCKERFILE_IMAGES=1` leaves
the image out, and then leaves this extension out of its catalog as well.
The extension's stack copies its own images into its own ECR repository: its
`ImageBootstrap` resource, the same code as the main stack's, copies the images
of this extension's template from the release's published layout before any of
its functions is created, and keeps the previous generation for a rollback. The decider's image is several gigabytes, and the copy streams each of its
layers in order, so an install or an update to a new image spends several minutes in
`ImageBootstrap`.

From a checkout, the same install is:

```bash
idp-feature-cli deploy --from-code ./feature-platform/decision-model-decider \
    --host-stack-name <your IDP stack> --wait
```

The function makes no network calls: the model is inside its image.

### How the image is built

`idp-cli publish` builds the image with the upstream repository's
`deploy/lambda/Dockerfile`, using the image build's `dockerfile` recipe. The pins
are in the extension's `image/image.json`. The build downloads the model and its
base model, folds the model's adapter into the base model, converts and quantizes
it, and compiles the inference library, so the publishing host reaches
`github.com`, `huggingface.co`, `public.ecr.aws`, PyPI and the PyTorch package index.
Those steps run arm64 code, and this image does not build under QEMU emulation: in
one build on an x86_64 host in December 2026, compiling llama.cpp took about 2.5 hours
under QEMU, and the model conversion then crashed (PyTorch's CPU-feature detection
reads a sysfs entry QEMU does not provide). Its `image.json` therefore does not declare
it `qemuSafe`. On an arm64 Linux host the publish builds it locally and natively. On an
x86_64 host it builds it in an AWS CodeBuild arm64 build in the publishing account (the
remote arm64 builder, described in
[Deployment](../deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)),
which in December 2026 took about 8 minutes end to end, so the CodeBuild environment, not the
publishing host, reaches the sites above. `--remote-arm64-builder never` makes the
publish stop with an error instead, and `IDP_SKIP_DOCKERFILE_IMAGES=1` leaves this
image (and the Test Set Generator's) out on purpose, in which case this extension
cannot be deployed from that publish. The project's own release publish builds it
too, unless it is run with `IDP_SKIP_DOCKERFILE_IMAGES=1`. The image is about
2.7 GB. The Dockerfile's `BASE` argument is set to the same pinned
AWS Lambda python3.12 arm64 base every other Python image uses. The build is not
byte-reproducible, because its package installs resolve against what their servers
serve on the day; the digest the published template names is the digest of the
publish that built it.

The image carries the licences of what it contains under `/licenses/`: the
strands-decider `LICENSE` and `THIRD_PARTY_NOTICES.md`, the model's `LICENSE.md`
(Apache-2.0), the Qwen3.5-2B-Base `LICENSE` (Apache-2.0), and llama.cpp's `LICENSE`
(MIT). The upstream Dockerfile does not keep them, so `image/image.json` adds them
(`addFiles`), each downloaded file pinned by its SHA-256. The vision tower comes
from the base model as the upstream build script downloads it, at the same pinned
revision as the text decoder, `b1485b2fa6dfa1287294f269f5fb618e03d52d7c`: the
script reads that revision from the `provenance.json` of the pinned model commit,
and `image/image.json` pins it too, so the publish checks with the Hub that it is a
commit and refuses a pin that differs from what that `provenance.json` records.

The files under `/opt/model` are built from the upstream weights rather than
copied, so the image also carries `/licenses/MODIFICATIONS.md`. It names each file
under `/opt/model` (`decider.gguf`, `vision.gguf` and the three files in
`assets/`), the upstream repository and revision each was derived from, its
licence, and what the build did to it: the adapter merged into the base model's
text decoder, the conversions to GGUF, the quantization of the decoder (Q8_0 at
the pinned source commit), and the llama.cpp
commit and PyTorch and Transformers versions that did them. The publish writes it
from the template `image/MODIFICATIONS.md.in`, filling in the pins it builds with,
and dates it by the latest commit date of the pinned Hub revisions, so every build
from the same pins writes the same file. The publish refuses an image that lacks
the notice or any of the five model files it describes.

## Use it

Open **Configuration**, select the `decision-model-decider` profile, and review it.
It is your default configuration with section classification changed:

```yaml
classification:
  strategy: split_then_classify
  split_then_classify:
    section_classification:
      method: decision_model
      pages: first
      decision_model:
        endpoint: arn:<partition>:lambda:<region>:<account>:function:GENAIIDP-decider:live
        input: images
        max_pages: 1
```

Activate the profile, or copy these settings into the profile you use. To use the
same function for extraction confidence, set
`extraction.confidence.method: decision_model` and its
`decision_model.endpoint` to the same ARN, which is the extension stack's
`DeciderEndpoint` output. Every setting is described in
[Decision Models](../decision-models.md).

The pipeline needs no new permission: its functions may already invoke any function
named `GENAIIDP-*`, alias included.

## What it builds, and from where

| Input | Pin | Key in `image/image.json` |
|---|---|---|
| Upstream source | `strands-labs/strands-decider` at commit `79bf6e7184c166990eec79034667cc0bfd445e12`, the latest commit to its `deploy/lambda` recipe when this extension was written, which added images on Lambda | `context.git` |
| Model | `StrandsAgents/strands-decider-2B-qwen3.5-v1-2610` on the Hugging Face Hub | `buildArgs.MODEL` |
| Model revision | Hub commit `4d27d8d7edcfd6616806c8684e20e2673684e283`. The model has no dated tags on the Hub, so it is pinned by commit | `buildArgs.MODEL_REVISION`, `huggingFaceModels` |
| Base model | `Qwen/Qwen3.5-2B-Base` at the revision the pinned model commit records in its `provenance.json` (`b1485b2fa6dfa1287294f269f5fb618e03d52d7c`), used for both the text decoder and the vision tower | `huggingFaceModels`, set to that recorded revision |
| Vision tower | included, so requests may carry page images | `buildArgs.VISION` |

These are publish inputs: a stack cannot change them, and the four stack
parameters that used to choose them (`DeciderSourceRevision`, `ModelId`,
`ModelRevision`, `EnableVision`) are accepted for one release and ignored.

Each revision must be a full 40-character commit SHA, and the publish checks
each one before it builds:

- It fetches the source repository's branches and tags and fails unless one of
  them contains the commit, then builds from `git archive` of that commit.
  GitHub serves a fork's commits through the parent repository's URL too, which
  is why containing it is required, not merely fetching it.
- It asks the Hub what each model revision (the model's and its base model's)
  resolves to and fails unless the answer is the revision itself, and fails unless
  the base model revision is the one the model's `provenance.json` records at its
  pinned commit. A branch name such as `main` resolves to a different
  string, its current commit, so a branch cannot be passed off as a pin.

The publish caches the build by a hash of these inputs, so a second Region's
publish on the same host reuses it. The template names the image by its digest:
a release whose image did not change updates nothing in the function, and the
repository keeps the previous release's images, so a rollback finds them.

## Licence

The weights are downloaded from the Hugging Face Hub by the publish build and
ship inside the published image, which the install copies into **your**
account. At the pinned model commit:

- The model (a LoRA adapter and a readout head) is released under the **Apache
  License 2.0**, according to its Hub licence tag and its `LICENSE.md`.
- Its base model, `Qwen/Qwen3.5-2B-Base`, is released under the **Apache License
  2.0**, according to its Hub licence tag. The image holds the base model's weights
  with the adapter folded in, and its vision tower. `/licenses/MODIFICATIONS.md`
  in the image states how each of those files was derived from the upstream
  releases (see [How the image is built](#how-the-image-is-built)).
- The model's `LICENSE.md` also describes its training data: public datasets under
  a range of licences, some of them ShareAlike and some with custom or unstated
  terms, listed source by source in the model repository's `training/sources.md`.
  Review those terms against your own use.
- The upstream source the image is built from, `strands-labs/strands-decider`, is
  released under the Apache License 2.0.

If you publish with another model or revision in `image/image.json`, the licence
is whatever that model's repository states at that commit: check it first.

## Cost

The figures in the list below are the upstream recipe's own us-east-1
measurements and list prices, from its `deploy/lambda/README.md`; the paragraph
after it is what was measured on this extension.

- **Per call.** The function runs at 10,240 MB on arm64 and is billed by duration.
  Upstream measured a short request at about 1.6 to 2.4 seconds and a 4,000-token
  one at 29 to 45 seconds. Section classification makes one call per section.
- **At rest, SnapStart off (the default).** The image in ECR, about $0.25 a month.
  A new execution environment loads the model before it answers its first request.
  With the vision tower, which this extension includes by default, upstream
  measured 16 to 34 seconds for that load, and 3 minutes for the first environment
  after a deploy; without it, up to about 30 seconds for the first request. The configuration's `timeout_ms` default, 300,000, allows for that.
- **At rest, SnapStart on.** About $39.50 a month for the published version's
  snapshot, whether or not anything calls it, and a new execution environment
  answers in seconds. Each install or update that changes the image, SnapStart, tracing or
  the extension's release publishes a new version and deletes the one it replaces,
  so only one snapshot is billed.
- **Install.** No build: the install copies the published image.

Measured on this extension, in the same us-east-1 install, with one page image and
the six classes of the default configuration: the first request to a new execution
environment took 43.6 seconds end to end, of which loading the model was 31.9, and
the next request to the same environment took 7.8 seconds. The function ran on
Graviton2 both times.

`config_library/pricing.yaml` prices `decision_model/GENAIIDP-decider`, so calls
appear in the cost report under that name. Under another `DeciderFunctionName`, add
an entry for it.

## Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `DeciderFunctionName` | `GENAIIDP-decider` | The function's name. It must start with `GENAIIDP-`. A second host stack in the same account and Region needs another name, because function names are unique there. |
| `EnableSnapStart` | `false` | SnapStart on the published version. See [Cost](#cost). |
| `ReservedConcurrency` | `0` | Reserved concurrency for the function; `0` reserves none. Each concurrent call is a 10,240 MB execution environment drawn from the account's Lambda concurrency, shared with the rest of the pipeline. To cap the decider's share, set it to at most the host's `MaxConcurrentWorkflows` times the configuration's `decision_model.max_concurrency`. A reservation the account cannot spare fails the install, which is why none is the default. |
| `EnableVision`, `DeciderSourceRevision`, `ModelId`, `ModelRevision` | the pins above | Deprecated and ignored: what the image is built from is pinned at publish time in `image/image.json`. |
| `AlarmEmail` | empty | An email address for two alarms on the function, on errors and on throttles. When set, the stack creates the alarms, an SNS topic encrypted with the host's key, and an email subscription, which delivers nothing until the recipient confirms it. Empty creates none of them. A throttle means the account's Lambda concurrency, or `ReservedConcurrency`, could not hold another 10,240 MB execution environment. |
| `EnableXRayTracing` | `true` | X-Ray tracing for this stack's functions. An extension stack does not receive the host's setting. |
| `LogRetentionDays` | `30` | Retention for the function's and the custom resource's log groups. |

## Logs

The function logs to `/<extension stack>/lambda/DeciderFunction`, one line per
request with its latency, its token count and the host CPU. The image is built
by the publish, so a build failure is reported by `idp-cli publish`, with the
build's output in its log.

## Regions

The install needs Lambda container images on arm64 in the stack's Region. That,
and SnapStart for a container-image function, have not been checked in the AWS
GovCloud (US) Regions; leave SnapStart off there unless you have confirmed it.

## Uninstall

Delete the extension stack. That removes the function and its versions, the ECR
repository with its images, the log groups and the configuration profile. If the profile is active, the host activates `default`
first. Before uninstalling, point any other profile that names the function's ARN
elsewhere: a profile that still selects the decision model fails each section it
classifies.
