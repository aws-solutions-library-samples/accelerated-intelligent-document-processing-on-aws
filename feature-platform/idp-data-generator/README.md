# Test Set Generator — Feature Platform extension

> Display name: **Test Set Generator**. Feature id (stable key): `idp-data-generator`.

Packages the SEED synthetic-document generator (the published **`seed-data`**
PyPI package) plus the accelerator's synthesis adapter (`idp_common.synthesis`)
as a **standalone, installable extension** for the GenAI IDP Accelerator — the
same pattern as **IDP AutoTune** and **sample-health-insurance-review**: a
separate CloudFormation stack that attaches to a deployed IDP host stack by
`MainStackName`, runs its AgentCore Runtime from an image built at publish time,
and registers
itself so it appears under **Extensions** in the host UI.

> **STAGED DRAFT — not yet deploy-verified end-to-end on this branch.** The code
> and packaging are complete and locally verified (Python compiles, template
> parses, imports resolve, and the arm64 runtime image builds and answers
> `/ping` locally), but the AgentCore runtime has NOT been run through a live
> ECR → AgentCore install cycle. That is the remaining validation step before
> release.

## Architecture

The generator is no longer vendored: **`seed-data` is pip-installed from PyPI**
and driven through its typed `Generator` API by `idp_common.synthesis.engine`
(the same adapter the CLI `idp-cli bootstrap` uses). Two execution surfaces:

- **BootstrapProcessor Lambda** (`bootstrap-processor/`) — SQS-driven. Authors a
  schema, writes the configuration profile to the host Configuration table, then
  *invokes* the AgentCore runtime. Installs `idp_common[synthesis]` only (light,
  no `seed-data`) — it doesn't generate documents itself.
- **AgentCore Runtime image** (`agent-source/Dockerfile` +
  `agent-source/runtime/handler.py`) — the arm64 container that actually runs
  generation, built at publish time by the image build's `dockerfile` recipe from
  `agent-source/image.json`. Installs `seed-data` + `idp_common[synthesis]`. It is
  built in two stages from the same Debian Python base. A `builder` stage has the
  compiler toolchain (`build-essential`) and installs every Python package into
  `/usr/local`. The published stage copies that `/usr/local` and installs only
  the Debian libraries the installed packages load, so the image has no `gcc`,
  `binutils` or `make`. That list was taken from the built packages: `ldd` of
  every ELF file under `site-packages`, plus the libraries WeasyPrint opens with
  `ffi.dlopen`. Those are GLib, Pango, PangoFT2, HarfBuzz and fontconfig for
  WeasyPrint; libGL, X11 and Xext for the non-headless `opencv-python` that
  augraphy requires; `libgomp1` for numba; and `libstdc++6`. The DejaVu and
  Liberation fonts are installed too. The list was derived from WeasyPrint 70.0,
  opencv-python 5.1.0.95 and numba 0.68.1, which the build resolves rather than
  pins, so a rebuild can install other releases of them. Whenever the image is
  rebuilt for a release, re-derive the list from the built packages, because a
  missing library fails only when its package is imported, and no offline test
  can see it. Its `RUN` steps execute arm64 code. `image.json` declares it `qemuSafe` (it built under
  QEMU in December 2026), so the publish builds it natively on an arm64 host, under
  QEMU where that is registered, and otherwise in the remote arm64 builder (an AWS
  CodeBuild arm64 build in the publishing account; `docs/deployment.md`).

### Third-party sources of the runtime image

The runtime image carries components whose source each release of this extension
publishes, because no Debian package installed them and they are a language
runtime or under a copyleft or dual licence: the image's CPython, svglib and
pyphen, certifi (pip's vendored copy and the package), and the FFmpeg and Qt
libraries the `opencv-python` wheel bundles, with opencv-python's own source
distribution, whose build scripts produced those libraries. The set is derived
from the built image by the publish's sources step, not listed here, and
`third-party-sources.json` at the repository root pins each source at its exact
version.

The image's group in that spec is the Debian base digest `image.json` pins, and
its `SOURCES.txt` (`/usr/share/doc/idp/SOURCES.txt`, which the image build adds
along with pyphen's licence texts in `/usr/share/doc/idp/pyphen/`) points at this
extension's own `sources/`:
`<release location>/extensions/idp-data-generator/<extension version>/sources/`,
with `SOURCES-MANIFEST.json` there listing each file's version, licence and
SHA-256. Both `idp-cli publish` and `idp-feature-cli publish` write it, and fail,
naming the component, when the image holds a version no source is pinned for.
So a change that moves the base image digest, the `seed-data` pin or anything it
resolves (opencv-python, pyphen, certifi) needs the matching spec entry, added with
`python -m idp_sdk._core.sources pin`. svglib is pinned in the Dockerfile for this
reason: a fresh build resolved a newer svglib than the pinned source, and the
publish refused it. See the deployment guide's
[Third-party sources](../../docs/deployment.md#third-party-sources).

### Fonts for the scan effects

augraphy's `Scribbles` effect draws handwriting with a TrueType font. Left to
itself it looks for `fonts/*.ttf` under the working directory and, finding none,
downloads a font archive from Font Squirrel; and it fetches any font URL it is
given, which the model choosing the effects can supply. Neither happens here. The
image carries Indie Flower (SIL Open Font License 1.1, copied unmodified from the
Google Fonts repository) at `/home/appuser/fonts/IndieFlower-Regular.ttf`, under
the runtime's working directory, with its licence at
`/usr/share/doc/idp/indie-flower/OFL.txt`, and the synthesis adapter
(`idp_common.synthesis.engine._scribbles_without_downloads`) builds every
`Scribbles` SEED asks for with `scribbles_text_font` set to that directory
(`IDP_SYNTHESIS_FONT_DIR`), whatever the model passed. Without the font it draws
line scribbles instead of text.

### Dependency isolation (important)

`seed-data` brings its own numpy 2.x stack (opencv/scikit-image/numba) and its own
Pillow. `idp_common`'s `ocr`/`evaluation`/`all` extras pin numpy and Pillow exactly,
and nothing keeps those pins in step with what `seed-data` and its dependencies
resolve. At the versions the image pins they differ for numpy and happen to agree
for Pillow (13.0.0 on both sides), and a later release on either side can split
them again. The image therefore installs only `idp_common[synthesis]`
(jsonschema-only), and the generator runs in its own container — never co-located
with those extras.

## What the generator's model can do

The AgentCore runtime installs `seed-data` **0.0.7**, pinned exactly in
`agent-source/Dockerfile`. The tools SEED gives its models can change between releases, so
re-read this section against the new release's source before moving the pin.
The inventory below was taken by reading the 0.0.7 wheel, not by running it.
The `Dockerfile` also pins `xhtml2pdf==0.2.28` and installs SEED's `augment`
extra, which the optional scan/fax effects need. It pins
`strands-agents-tools==0.8.12` and `strands-agents==1.71.0` as well. SEED 0.0.7's
document generator imports `file_write`, `editor` and `shell` from
`strands-agents-tools` when the module loads, and `strands-agents-tools` 0.9.0 made
all three raise `ImportError`, so an image with 0.9.0 fails every generation job
before it writes a document. 0.8.12 is the newest release that still has them, and
it satisfies SEED's `>=0.8`; the three tools log a deprecation warning when called.
`strands-agents` is pinned to the release that pair was checked with in a built
image. Move the `strands-agents-tools` pin only with the `seed-data` pin, to a SEED
release that no longer imports those tools. The `strands-agents` pin can move on its
own, for example for a security fix, after checking in a built image that the three
tools still import and run. The three modules in 0.8.12 differ from 0.9.0's only by
that import guard and the wording of the deprecation message, so the inventory
below holds for 0.8.12. The pin does not change which Pillow the image resolves:
0.8.12 and 0.9.0 both declare `pillow<14.0.0,>=12.1.1`.

`idp_common.synthesis.engine` calls only `Generator(...).generate_batch`, and it
names the PDF backend explicitly (`SEED_RENDERER = "xhtml2pdf"`). These are the
agents that path builds and the tools each one holds:

| Agent (SEED module) | Tools |
|---|---|
| Scenario planner (`stages/batch.py`) | none |
| Data generator (`stages/data.py`) | `save_json_file`, `calculator`, `random_roll` |
| Data critic (`stages/data.py`) | `calculator` |
| Document generator (`stages/document.py`) | `file_write`, `editor` (both from `strands-agents-tools`), `read_json_file`, `random_roll`, `render_html_to_pdf` |
| Document critic (`critique.py`) | none |
| Augmentor (`stages/augment_stage.py`) | `apply_augmentation` |
| Augmentation critic (`augment.py`) | none |

What those tools can and cannot do:

- **No tool takes a URL as an argument or makes an HTTP request of its own.**
  `calculator` evaluates arithmetic over an AST allowlist rather than with
  `eval`, and `random_roll` returns a boolean. Rendering is the one place a
  fetch can happen, described below.
- **`shell` is not in the set.** SEED gives the document generator the
  `strands-agents-tools` `shell` tool only with its `reportlab` backend, so that
  the model can run the Python script it writes. The adapter names `xhtml2pdf`
  so that SEED's default changing cannot add it.
  `tests/unit/synthesis/test_engine.py` in `idp_common_pkg` checks that.
- **`file_write` and `editor` read and write any path the image's `appuser` can.**
  `editor`'s `view` command returns a file's contents to the model, so anything
  `appuser` can read can enter the model's context. `BYPASS_TOOL_CONSENT=true`
  on the runtime turns off their interactive confirmation, which would otherwise
  cancel every call in the headless runtime. Neither one makes a network call.
- **Rendering loads local and inline resources only.** `render_html_to_pdf`
  renders the HTML the document generator wrote. SEED calls `xhtml2pdf` with no
  access policy, and xhtml2pdf's default policy fetches public `http(s)`
  references (images, stylesheets, `@import`, fonts) while the PDF renders. The
  adapter therefore replaces SEED's `xhtml2pdf` backend before generation with
  one that passes `ResourceAccessPolicy(allow_remote=False)`
  (`_render_without_remote_fetches` in `engine.py`). A remote reference is then
  logged by xhtml2pdf and left out of the PDF, and the render carries on;
  SEED's generator prompt does not ask for remote resources. Inline `data:`
  resources still load. Local reads stay confined, as with SEED's own call, to
  the process's working directory, which is the runtime user's home directory
  (`/home/appuser`). A file there, including one the model writes there or
  augraphy's cache, can be loaded; a file the model writes beside its HTML in
  the job's temporary directory is not. That policy exists
  in xhtml2pdf 0.2.27 and 0.2.28 and not in 0.2.17. If the installed xhtml2pdf has no
  `xhtml2pdf.config.resources`, or SEED no longer keeps its backends in
  `seed_data.tools._HTML_RENDERERS`, the adapter logs
  `Render fetch policy not applied` and SEED's own renderer is used, which
  fetches remote references.
- **The model has no AWS tool.** The runtime's role can read, write and delete
  objects in the TestSet bucket, read and write the Working bucket, read the
  configuration table, and write both this extension's job tracking table and
  the host's tracking table. Only the runtime handler and the adapter use those
  permissions; no tool the model holds calls S3, DynamoDB or any other AWS API.

The model's context holds the document class schema (from the configuration
profile, or authored from your description), the scenario text, the data it
generates, and whatever it reads with `editor`.

### Network mode

The runtime is created with `networkMode: PUBLIC`
(`agentcore_runtime_lambda/index.py`), which gives it outbound internet access.
It needs that access, or an endpoint per service, to reach Amazon Bedrock
Runtime, Amazon S3, Amazon DynamoDB, AWS KMS, Amazon ECR, CloudWatch Logs and
metrics, AWS X-Ray and AgentCore workload identity. VPC mode with no internet
route would need a VPC endpoint for each of those, and it has not been tested
with this extension, so the extension does not offer it. When the adapter has
applied its render policy, no tool the model holds makes a network request; when
it has not, it logs `Render fetch policy not applied`. If your
account requires that the runtime itself have no internet route, do not install
this extension until a VPC option exists.

## Layout

```
feature-platform/idp-data-generator/
  feature.yaml              manifest
  template.yaml             SAM stack (ECR+AgentCore+Bootstrap+FeatureApi+ui-deployer)
  agent-source/             the AgentCore image's build context
    Dockerfile              builds the arm64 image (pip install seed-data + idp_common)
    image.json              the publish-time build: context, idp_common_pkg, pinned base
    requirements.txt        image deps: idp_common_pkg[synthesis] + AgentCore/SigV4
    runtime/handler.py       AgentCore /invocations + /ping entrypoint
  bootstrap-processor/       SQS processor: authors schema, invokes the runtime
  contracts/                 generation-job.schema.json: the BootstrapQueue message
  ui-deployer/handler.py     copies UI bundle to host WebUIBucket + registerFeature
  feature-api/handler.py     POST /generate, /generate-from-config, /estimate-cost,
                             /suggest-scenario; GET /jobs, /jobs/{id}, /config
  feature-ui/                React UMD landing page (points to Test Studio)
```

## Entry points

- **Quick Start** (host, core): the onboarding agent finds this extension in the
  installed-features registry (`featureId: idp-data-generator`) and sends a
  generation job straight to the BootstrapQueue, at the `generationQueueArn` the
  extension registered.
- **Test Studio → Test Sets**: a "Generate Synthetic Data" button (shown only
  when this extension is installed) opens a modal that POSTs to the feature API's
  `/generate` or `/generate-from-config`, which enqueues the job.

Both end on BootstrapQueue → BootstrapProcessor → AgentCore runtime → test set
written to the host TestSet bucket (Test Studio auto-discovers the
`{testSetId}/input` + `{testSetId}/baseline` layout).

The job message is specified by `contracts/generation-job.schema.json`, which
allows no key the processor does not read. Quick Start's tests
(`lib/idp_common_pkg/tests/unit/synthesis/test_quick_start_tools.py`) and the
feature API's (`feature-api/tests/test_generation_job_contract.py`) validate every
message they send against it, and the second also holds the processor's reads to
it. Quick Start ships with the host and this extension ships on its own, so a key
added, renamed or removed changes the schema, both senders and the processor in
one change. Nothing validates the message at runtime, and the processor ignores a
key it does not read. A host that still sends a key removed from the schema keeps
working. The other direction is silent: the extension upgrades on its own
schedule, so a key added here takes effect only once the installed extension's
processor reads it, and a sender must work when it is ignored, or check the
extension's `installedVersion` first.

## Host contract this extension depends on

Stable interface owned by the accelerator (must not break):
- Host exports via `Fn::ImportValue ${MainStackName}-X`: `ConfigurationTableName`,
  `WorkingBucketName`, `TestSetBucketName`,
  `CustomerManagedEncryptionKeyArn`, `WebUIBucketName`, `UserPoolId`,
  `UserPoolClientId`, `ConfigurationBucketName`. (`TestSetBucketName` and
  `ConfigurationBucketName` are re-exported by the host's FeaturePlatformStack —
  added for this extension. `ConfigurationBucketName` lets the bootstrap
  processor record the revision of each profile it saves; a host that predates
  that export cannot install this extension from version 0.1.5 on.)
- Config storage: `idp_common.config.ConfigurationManager` (gzip-compressed
  Binary format) — the extension installs `idp_common` so it shares the host's
  exact read/write format rather than vendoring or round-tripping.
- Feature registration: direct `lambda:Invoke` of the host's
  `RegisterFeatureFunction` Lambda with the resolver event shape
  `{info: {fieldName}, arguments, identity}`. (AppSync was removed from the
  accelerator; the event shape is unchanged from that era, which is why it still
  looks like a GraphQL resolver event.)
- Per-job status is feature-owned (BootstrapTrackingTable), read via the
  FeatureApi `GET /jobs/{id}` — there is no host status channel.

## Publish & install

```bash
# idp-feature-sdk is first-party (lib/idp_feature_sdk) and is NOT installed from
# PyPI — install it from the local checkout. See docs/dependency-confusion.md.
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_feature_sdk   # from the repo root
cd feature-platform/idp-data-generator
idp-feature-cli publish --feature-bucket <your-bucket>                 # dev
idp-feature-cli publish --feature-bucket <dist-bucket> --make-public   # release
```

Install = the CloudFormation quick-create URL with `MainStackName=<your IDP stack>`.
`idp-feature-cli build` runs the same build offline (no AWS) to verify first.

## Remaining validation (before release)
- ⏳ Live install cycle: the published arm64 image (`seed-data` +
  `idp_common[synthesis]`) → ECR → AgentCore runtime → end-to-end generate.
- ⏳ FeatureApi request/response contract vs. the Test Studio modal.
- The `feature-ui` page is a landing card that points to Test Studio → Test Sets
  → Generate Synthetic Data (the host modal, with profile/class dropdowns, is the
  single source of truth); the feature bundle intentionally doesn't duplicate it.
