# Decision Model: Strands Decider (`decision-model-decider`)

A Feature Platform extension that deploys the
[Strands Decider](https://github.com/strands-labs/strands-decider), a decision
model, as the Lambda function `GENAIIDP-decider` for the pipeline's decision-model
client (`lib/idp_common_pkg/idp_common/decision_model/`) to call. User guide:
[docs/extensions/decision-model-decider.md](../../docs/extensions/decision-model-decider.md).

| Path | What it is |
|---|---|
| `template.yaml` | ECR repository, the function with its version and `live` alias, and the ui-deployer, all container images pinned by digest |
| `image/image.json` | What the publish builds the decider's image from: the upstream source commit, the model and its Hub commit, the vision tower (the image build's `dockerfile` recipe) |
| `ui-deployer/` | Copies the UI bundle, registers the feature, and installs `config-preset/` with the alias ARN filled in as the section-classification endpoint |
| `config-preset/section-classification.yaml` | The profile the install adds, inactive |
| `feature-ui/` | An information page, built from `feature-platform/sample-feature/feature-ui` |

The image is upstream's `deploy/lambda/Dockerfile`, built unchanged at publish
time at the commit `image/image.json` pins, with its `BASE` argument set to the
pinned AWS Lambda python3.12 arm64 base. Both revisions must be full commit SHAs;
the build refuses a source commit no branch or tag of the repository contains,
and asks the Hub that the model revision is a commit. The Dockerfile's steps run
arm64 code natively: under QEMU the model conversion crashes, so `image.json` does
not declare it `qemuSafe`, and from an x86_64 host the publish builds it in the
remote arm64 builder, an AWS CodeBuild arm64 build in the publishing account (see
the user guide and `lib/idp_sdk/idp_sdk/_core/images/remote.py`). Changing a pin is an
extension release: bump `version` in `feature.yaml`, check the new model
commit's licence, and update `addFiles` in `image/image.json`, which puts the
licence and notice files under `/licenses/` in the image, each URL pinned by
SHA-256 (the build refuses a file whose bytes changed).

Tests: `ui-deployer/tests`, run by `make test` and `make test-packages-cicd`; the
recipe itself is tested in `lib/idp_sdk/tests/unit/test_images_dockerfile_recipe.py`.

Publish and deploy with the SDK CLI, as for any extension:

```bash
idp-feature-cli validate .
idp-feature-cli deploy --from-code . --host-stack-name <host stack> --wait
```
