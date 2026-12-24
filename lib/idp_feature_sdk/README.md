# idp_feature_sdk

Publisher package for the IDP Accelerator Feature Platform. Exposes the
`idp-feature-cli` command used to build and publish installable extensions. For
the end-to-end authoring walkthrough see the
[Feature Platform Developer Guide](../../docs/feature-platform-developer-guide.md).

`idp-feature-cli` is used to:

1. Validate a feature project against the Feature Platform manifest schema.
2. Build the feature's UMD UI bundle and run `sam build` + `sam package` so the
   template's Lambda `CodeUri:` paths are rewritten to `s3://...` (required:
   CloudFormation runs the SAM transform server-side when deploying via
   TemplateURL and rejects local paths).
3. Validate the built UI bundle against the host's registration contract.
   When the template's functions are container images, build them (arm64, with
   the accelerator's image engine), upload them as an OCI layout to
   `<prefix>/extensions/<featureId>/<version>/images/`, and write their digests
   and the image bootstrap into the template. A template that still holds a
   publish token is never uploaded. See
   [Extensions whose functions are container images](../../docs/feature-platform-developer-guide.md#extensions-whose-functions-are-container-images).
4. Zip, hash, and upload all artifacts to the "feature bucket" (or to the local
   marketplace-simulator's bucket) in the version-free extension layout
   (`<prefix>/extensions/<featureId>/…`).
5. Write/update `<prefix>/extensions/<featureId>/latest.json` so the main
   stack's `listInstalledFeatures` resolver picks up the new version.
6. Optionally register the feature with the marketplace-simulator so it can
   flow through `GetEntitlements` during local testing.

## Prerequisites

- **Python 3.12+**
- **AWS SAM CLI** (`sam`) on `PATH` — required by `build`, `publish`, and
  `deploy` to package the feature's Lambda functions. Without it those commands
  fail fast with a clear message.
- **Node.js** (only if the feature's `ui.build` steps run a bundler).
- **The accelerator checkout's `idp_sdk`** (`make setup`, or
  `pip install -e lib/idp_common_pkg -e lib/idp_sdk`, both on one command) for
  `publish`, `publish-pack`, `deploy --from-code` and `deploy-pack --from-code`,
  which share the image build and the template checks with
  `idp-cli publish`. The other commands do not need it. It is not a declared
  dependency, because it must come from the checkout, never by name from a
  package index.
- **Docker with buildx**, and a checkout of the accelerator, when the template's
  functions are container images: the checkout the project is inside, or, for a
  project kept in a repository of its own, the one `--platform-checkout` (or
  `IDP_PLATFORM_CHECKOUT`) names. See [Out-of-tree
  extensions](../../docs/feature-platform-developer-guide.md#out-of-tree-extensions-a-repository-of-their-own)
  for how such a project names its paths.

## Install (editable)

```bash
# Every command except publish, publish-pack and the two deploys --from-code
pip install -e lib/idp_feature_sdk
# All of them: the publishing commands also need the checkout's SDK
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_feature_sdk
```

## CLI

```bash
# Validate a feature project in-place: feature.yaml against its schema, and
# template.yaml against the host-value contract (idp_feature_sdk.host_values)
idp-feature-cli validate ./my-feature

# Build artifacts into ./my-feature/dist/
idp-feature-cli build ./my-feature

# Validate → build → upload → update latest.json → print Launch Stack URL.
# --bucket-basename is a basename — the region is appended automatically (so
# `idp-marketplace-dev` in us-east-1 becomes `idp-marketplace-dev-us-east-1`),
# matching `idp-cli publish`. Omit it to use the per-account default bucket.
# A named bucket that does not exist yet is created first, private and SSL-only.
idp-feature-cli publish ./my-feature \
    --bucket-basename idp-marketplace-dev \
    --region us-east-1

# Also register with the local simulator (for end-to-end testing)
idp-feature-cli publish ./my-feature \
    --bucket-basename idp-marketplace-dev \
    --region us-east-1 \
    --register-with-simulator http://127.0.0.1:8080 \
    --simulator-product-code prod-docs-by-status
# A deployed simulator whose /admin routes are served only by an IAM-authorized
# control endpoint (a Lambda function URL): pass that URL instead, and the call
# is SigV4-signed for service `lambda` with your AWS credentials
# (idp_feature_sdk.simulator_auth). `deploy --from-code` reads the same endpoint
# from IDP_SIMULATOR_CONTROL_ENDPOINT, else from the host's
# FeaturePlatformSimulatorControlEndpoint parameter.

# Install one feature into a RUNNING host stack (per-extension analogue of
# `idp-cli deploy`). Two modes, mirroring `idp-cli deploy`:
#
#   A) --from-code: publish from source, then create-or-update the feature's
#      CloudFormation stack — the same stack a console install creates, so
#      re-running it upgrades in place.
idp-feature-cli deploy --from-code ./my-feature \
    --host-stack-name IDP-FeaturePlatform
    # --region defaults to the AWS session region (like `idp-cli deploy`)
    # --bucket-basename defaults to idp-accelerator-artifacts-<account>-<region>
    # --wait (opt-in) blocks until the stack reaches a terminal state
#
#   B) --template-url: deploy an ALREADY-published template (no rebuild). The
#      feature bucket is parsed from the URL unless --bucket-basename is given.
idp-feature-cli deploy \
    --template-url https://<bucket>.s3.<region>.amazonaws.com/extensions/<id>/template.yaml \
    --host-stack-name IDP-FeaturePlatform

# Either mode takes the template's parameters as `idp-cli deploy` does; on an
# update, every parameter not given keeps its value:
#     --parameters "CoreWorkflowsIamApiUrl=https://api.example.com,CoreWorkflowsIamApiId=abc"

# Inspect the manifest schema
idp-feature-cli show-schema
```

`deploy` decides where the extension reads the host's values
(`idp_feature_sdk.host_values.choose_source`): it reads
`/idp/<host>/ContractVersion` with `ssm:GetParameter`, so the identity running it
needs that grant on `arn:<partition>:ssm:<region>:<account>:parameter/idp/<host>/*`
even against a host of 0.6.18, and also when `--role-arn` passes a CloudFormation
service role, which does not make this read. Without the grant it stops before
creating anything, naming the permission, the ARN and the identity
(`host_values.access_denied_message`); it does not fall back to exports, which a
Terraform host does not have. It also reads the template's parameters (locally
with `--from-code`, with `cloudformation:ValidateTemplate` with `--template-url`).
It passes `HostValueSource=ssm` to a host that publishes the values, `exports` to a
CloudFormation host that does not, and refuses a Terraform host that does not.
CloudFormation then resolves the values with `ssm:GetParameters`, as the service
role when one is passed and otherwise as the identity. The full list is under
"Permissions to install an extension" in
[the developer guide](../../docs/feature-platform-developer-guide.md#permissions-to-install-an-extension).

`deploy --parameters` and `deploy-pack --parameters` are parsed by
`idp_feature_sdk/parameters.py`, the byte-identical copy of `idp-cli`'s parser.
What is done with the values is `idp_feature_sdk.stack_parameters`: each key is
checked against the template (`check_requested`, which lists the valid keys in its
refusal), a `--parameters` value wins over the command's own option for the same
key, and on an update `stack_parameters` submits `UsePreviousValue` for every
current parameter not given, as `idp-cli deploy` does. `deploy-pack` alone passes
`follow_changed_defaults` to `pack.create_or_update_stack`, so that a wrapper value
still at the running wrapper's default follows a changed default (the
publish-baked bucket, prefix and `FeatureVersion`); it reads those defaults with
`cloudformation:GetTemplateSummary` and refuses the update if it cannot, and it
passes `keep_on_update=["HostStackName"]` so an update keeps the host name the
stack has. With `--terraform` the values go to
`IDPClient.terraform.deploy_extension(extra_parameters=...)`, and the root
configuration keeps them in `idp-cli-parameters.json` for the next deploy. See
[Template parameters](../../docs/feature-platform-developer-guide.md#template-parameters---parameters).

### `deploy` vs `publish` vs `deploy-pack`

| Command       | What it does                                                                 |
|---------------|------------------------------------------------------------------------------|
| `publish`     | Uploads artifacts to S3; prints a Launch Stack URL. Does **not** touch CFN.  |
| `deploy`      | Create-or-update **this feature's** stack into an existing host — either `--from-code` (publish first) or `--template-url` (already published). |
| `deploy-pack` | Create-or-update a self-contained *pack* that stands up its **own** host stack — re-running against an existing wrapper stack updates it in place. |

A **pack** (`publish-pack` / `deploy-pack`) publishes its feature artifacts
exactly like `publish` — shared publisher, so the same `extensions/<id>/`
version-free layout and the same baked tokens — then bakes the publish
**bucket + version-free prefix + version** into its wrapper template's
parameter defaults. The pack's feature stack reads those artifacts *in place*
via IAM; there is no seller bucket and no pre-stage copy. Declare the wrapper
parameter names under `pack.wrapperParameters` in `feature.yaml`:

```yaml
pack:
  wrapperTemplatePath: deploy.yaml
  wrapperParameters:
    hostTemplateUrlParam: IdpAcceleratorTemplateUrl
    featureBucketParam:   FeatureBucket          # bucket holding the artifacts
    prefixParam:          FeatureArtifactPrefix  # e.g. extensions/<id>
    versionParam:         FeatureVersion
```

(The pre-`#375` `artifactSourceParam` / seller-bucket model is gone; wrappers
that still declare it must migrate to `featureBucketParam` + `prefixParam`.)

`deploy-pack` is **create-or-update** (like `deploy`, `idp-cli deploy`, and
`idp-mp-sim deploy`): it creates the wrapper stack if absent and **updates** it
if it already exists, so re-running pushes pack changes to a deployed wrapper
instead of failing with `AlreadyExistsException`. A no-op update (nothing
changed) exits 0 with an "already up to date" message. For a pack whose feature
install is a nested `AWS::CloudFormation::Stack`, an in-place wrapper update with
a bumped `FeatureVersion` cascades into the nested stack and picks up the
republished version-pinned artifacts; the wrapper's host custom resource treats
`Update` as a no-op, so the running host is left undisturbed.

`deploy` is the fast inner loop for iterating one extension from source against
a live IDP deployment. The feature stack is named
`<host-stack-name>-feature-<feature-id>` by default (override with
`--stack-name`) — identical to what the host's `getFeatureLaunchUrl` resolver
uses for a console install, so a CLI deploy updates that same stack rather than
creating a duplicate. The `RegisterFeature` custom resource in the template runs
on every deploy, self-registering the feature and copying its UI bundle.

Typical output of `publish`:

```
✓ Validated feature.yaml (docs-by-status v1.0.0)
✓ Validated UI bundle (42,103 bytes, sha256 d4e5f6…)
▸ Running sam build…
▸ Running sam package…
✓ SAM package complete → .aws-sam/packaged.yaml
✓ Uploaded s3://idp-marketplace-dev/features/extensions/docs-by-status/template.yaml
✓ Uploaded s3://idp-marketplace-dev/features/extensions/docs-by-status/1.0.0/ui-bundle.js
✓ Uploaded s3://idp-marketplace-dev/features/extensions/docs-by-status/1.0.0/manifest.json
✓ Updated s3://idp-marketplace-dev/features/extensions/docs-by-status/latest.json → 1.0.0

🚀 Launch Stack URL (placeholder MAINSTACKNAME):
https://console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/quickcreate?...
```

## Artifacts-bucket security

The artifacts bucket (`idp-accelerator-artifacts-<account>-<region>` when you
omit `--bucket-basename`) is hardened by `ensure_artifacts_bucket`:

| Control | New bucket | Pre-existing bucket |
|---|---|---|
| `EnforceSSLOnly` bucket policy (deny `s3:*` when `aws:SecureTransport` is false) | Applied; failure is fatal | Applied best-effort — a `PutBucketPolicy` denial warns and continues |
| S3 Block Public Access (all four flags) | Enabled; with `--public`, `BlockPublicPolicy` and `RestrictPublicBuckets` off | **Left untouched**, except that `--public` on the default bucket turns those two off |
| `PackPublicArtifactsRead` public read on `host/*` (default bucket only) | Only with `--public` | Only with `--public`; an existing statement is kept as it is |
| Public read on the extension's `[<prefix>/]extensions/<featureId>/*` (`IdpPublicRead<hash>`) | Only with `--public`, written by the publish | Only with `--public`; refused, before any upload, when the bucket's BPA blocks public policies |

The prefix grant persists until its statement is removed from the bucket policy: a
later publish without `--public` does not withdraw it, so that version is readable
too. On the default bucket, a `PackPublicArtifactsRead` statement an earlier release
wrote with `extensions/*` also has to go before any extension there is private. `publish`, `publish-pack` and `deploy-pack` with `--public` write no object ACL (`seller-service publish-endpoint`'s activation pointer still does): buckets with S3's default Object Ownership
(`BucketOwnerEnforced`) refuse them, so every grant is a bucket-policy statement, one
per published prefix (`grant_public_read_on_prefix`). After uploading, the publish
requests the template with no credentials and does not move `latest.json` if that
is refused. `deploy-pack --from-code --public` grants the host accelerator's
`--host-artifacts-prefix` the same way, on any bucket, after `idp-cli publish` has
written it, and checks `idp-main.yaml` without credentials.

Two deliberate asymmetries:

- **Block Public Access is never changed on a `--bucket-basename` bucket the CLI
  didn't create.** Relaxing it could silently revert a manual security remediation
  and would give effect to any other public statement in its policy, so such a
  bucket keeps whatever BPA settings its operator set, and `--public` on one that
  blocks public policies is refused with the settings named.
- **`EnforceSSLOnly` *is* applied to pre-existing buckets**, because it only
  ever *tightens* access. It's merged additively: your own statements survive,
  and a stale `EnforceSSLOnly` is replaced rather than duplicated, so
  re-publishing is idempotent. On a bucket you own but haven't granted us
  `s3:PutBucketPolicy` on, the publish warns and continues rather than failing
  — add the statement manually in that case.

ARNs use the region's real partition (`arn:aws-us-gov:` in GovCloud), mirroring
`arn:${AWS::Partition}:` in the CloudFormation templates.

The default bucket is used only if your account owns it. `ensure_artifacts_bucket`
looks it up with `ExpectedBucketOwner` set to the caller's account, and every later
request to it from `publish`, `publish-pack`, `deploy-pack`, `deploy --from-code`
and `seller-service publish-endpoint` carries the same value; before `sam package`,
which uploads with its own client, an owner-checked `HeadBucket` confirms it. If a
bucket of that name belongs to another account, the command stops with an error
naming the bucket (`BucketNotOwnedError` from the Python API) and uploads nothing;
it does not switch to another bucket name. S3 gives the same answer when the
identity lacks `s3:ListBucket` on a bucket the account does own. A bucket whose
name is not this account's default artifacts bucket is used as given.

## Build & package commands in `feature.yaml`

The publisher can (re)build the UI bundle and package agent source before
uploading. Declare the commands as **structured step lists** — each step is an
`argv` array executed directly (`shell=False`, so no `&&`, pipes, globs, or
variable expansion), with an optional `cwd` relative to the project root:

```yaml
ui:
  bundlePath: feature-ui/dist/ui-bundle.js
  build:
    - cwd: feature-ui
      argv: ["npm", "ci"]
    - cwd: feature-ui
      argv: ["npm", "run", "build"]

agentSource:
  artifactPath: dist/agent-source.zip
  package:
    - argv: ["python3", "scripts/package_agent.py"]
```

Steps run in order; publishing aborts on the first non-zero exit. Because no
shell is involved, there is no command-injection surface (Bandit B602) and the
manifest stays portable across shells/OSes. Anything that genuinely needs shell
features belongs in a script the step invokes (e.g.
`argv: ["bash", "scripts/build.sh"]`).

The legacy single-string forms (`ui.buildCommand`, `agentSource.packageCommand`)
are still accepted for existing manifests but are **deprecated** — they run
through a shell and emit a runtime deprecation notice. A manifest may declare
either the structured or the legacy form, not both.

## Library API

```python
from idp_feature_sdk import FeaturePublisher

FeaturePublisher(project_dir="./my-feature").publish(
    feature_bucket="idp-marketplace-dev",
    region="us-east-1",
)
```

## Relationship to other packages

```
lib/
├── idp_common_pkg/   # shared runtime (Document model, OCR, config)
├── idp_sdk/          # CLI for invoking the main IDP stack's API
├── idp_cli_pkg/      # CLI for deploying / operating the main IDP stack
└── idp_feature_sdk/  # THIS — publisher for installable features
```

None of these depend on each other (except at test time).
