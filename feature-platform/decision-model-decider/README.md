# Decision Model: Strands Decider (`decision-model-decider`)

A Feature Platform extension that deploys the
[Strands Decider](https://github.com/strands-labs/strands-decider), a decision
model, as the Lambda function `GENAIIDP-decider` for the pipeline's decision-model
client (`lib/idp_common_pkg/idp_common/decision_model/`) to call. User guide:
[docs/extensions/decision-model-decider.md](../../docs/extensions/decision-model-decider.md).

| Path | What it is |
|---|---|
| `template.yaml` | ECR repository, the function with its version and `live` alias, and the ui-deployer, all container images pinned by digest |
| `image/image.json` | What the publish builds the decider's image from: the upstream source commit, the model and its Hub commit, the base model's Hub commit, the vision tower (the image build's `dockerfile` recipe) |
| `image/MODIFICATIONS.md.in` | The template the publish fills in from those pins and writes into the image as `/licenses/MODIFICATIONS.md`: each file under `/opt/model`, what it was derived from, its licence and what the build did to it |
| `ui-deployer/` | Copies the UI bundle, registers the feature, and installs `config-preset/` with the alias ARN filled in as the section-classification endpoint |
| `config-preset/section-classification.yaml` | The profile the install adds, inactive |
| `feature-ui/` | An information page, built from `feature-platform/sample-feature/feature-ui` |

The image is upstream's `deploy/lambda/Dockerfile`, built unchanged at publish
time at the commit `image/image.json` pins, with its `BASE` argument set to the
pinned AWS Lambda python3.12 arm64 base. Every revision (the source commit, the
model's and the base model's) must be a full commit SHA; the build refuses a
source commit no branch or tag of the repository contains, asks the Hub that each
model revision is a commit, and refuses a base model revision other than the one
the model's `provenance.json` records at its pinned commit. The Dockerfile's steps run
arm64 code natively: under QEMU the model conversion crashes, so `image.json` does
not declare it `qemuSafe`, and from an x86_64 host the publish builds it in the
remote arm64 builder, an AWS CodeBuild arm64 build in the publishing account (see
the user guide and `lib/idp_sdk/idp_sdk/_core/images/remote.py`). Changing a pin is an
extension release: bump `version` in `feature.yaml`, check the new model
commit's licence, set the base model's `huggingFaceModels` pin and its `LICENSE`
URL to the base revision the new model commit's `provenance.json` records, update
`addFiles` in `image/image.json`, which puts the licence and notice files under
`/licenses/` in the image, each URL pinned by SHA-256 (the build refuses a file
whose bytes changed), and read `image/MODIFICATIONS.md.in` again, since it states
in prose what each build step does to the model files. Setting `VISION` to `false`
also means removing `/opt/model/vision.gguf` from `requiredFiles` and its section
from the template; otherwise the publish refuses the smaller image. A new source
commit also means copying the upstream lines the notice depends on into
`scripts/tests/fixtures/strands_decider_dockerfile_pins.txt` again.

Tests: `ui-deployer/tests`, run by `make test` and `make test-packages-cicd`; the
image's licence files and modification notice in
`scripts/tests/test_dockerfile_images_carry_licences.py`; the recipe itself in
`lib/idp_sdk/tests/unit/test_images_dockerfile_recipe.py`.

Publish and deploy with the SDK CLI, as for any extension:

```bash
idp-feature-cli validate .
idp-feature-cli deploy --from-code . --host-stack-name <host stack> --wait
```
