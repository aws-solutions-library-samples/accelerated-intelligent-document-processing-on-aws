---
title: "Release Runbook"
description: "How a release is built and published to S3, for publishing releases to buckets in your own account: preconditions, ordered steps, failure and recovery, post-release verification"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Release Runbook

This page explains how a release of the GenAI IDP Accelerator is built and published,
so that you can publish your own releases to S3 buckets in an AWS account you own. A
published release is a set of CloudFormation templates and build artifacts in S3 that
anyone with the template URL can deploy with **Launch Stack**, `idp-cli deploy` or the
CloudFormation console.

The page covers what a release consists of, what must be true before you publish, the
ordered steps, how to recover from a failed or broken publish, and how to verify the
result.

## What a release is

A release is one run of `idp-cli publish` per AWS region you want to serve. Each run
builds the solution from the checked-out source tree and uploads it to one bucket in
that region:

```bash
idp-cli publish --source-dir . --bucket-basename <basename> --prefix <prefix> \
  --region <region> --public --terraform --headless
```

- `--region` is the region the release is built for and published to.
- `--bucket-basename` names the bucket. The publisher appends the region, so the
  bucket it writes to is `<basename>-<region>`. If you omit the option, a name is
  generated for you.
- `--prefix` is the key prefix every object is written under.
- `--public` makes the published objects anonymously readable, which is what lets
  other accounts deploy the release. Leave it off for a private release that only your
  own account deploys. It covers the standard template and its artifacts only: the
  template variants written by `--headless` and `--govcloud` are uploaded without a
  public ACL, so on a public release they are not anonymously readable unless your bucket
  policy grants anonymous read.
- `--terraform` also generates the release's Terraform module from the templates just
  published and uploads it beside them under `<prefix>/<version>/terraform/`, with its
  checksum, adds the version to the `<prefix>/terraform/idp-terraform-versions.json` index,
  and updates the `<prefix>/terraform/idp-terraform-latest.json` pointer that
  `idp-cli deploy --terraform` reads by default. With `--public` the module is anonymously readable
  too. A release version cannot be republished with a different module: the module publish is
  refused before any module object is written, but by then the CloudFormation templates under
  `<prefix>/<version>/` have already been replaced, so cut a new version instead. See [Terraform deployment](terraform.md).
- `--headless` also generates the headless template variant (no web UI, Cognito or
  knowledge base) and uploads it as `<prefix>/idp-headless.yaml`, and with
  `--terraform` publishes the headless Terraform module beside the standard one:
  `<prefix>/<version>/terraform/idp-terraform-headless-<version>.zip`, its checksum,
  `<prefix>/terraform/idp-terraform-headless-versions.json` and the
  `<prefix>/terraform/idp-terraform-headless-latest.json` pointer that `idp-cli deploy
  --terraform --headless` reads. With `--public` the headless module is anonymously
  readable; the headless CloudFormation template is not (see the note on `--public`).
- `--clean-build` forces every component to rebuild instead of reusing cached builds.

`make publish REGION=<region> BUCKET_BASENAME=<basename> PREFIX=<prefix> PUBLIC=1` is a
wrapper around the same command. The repository's own release script,
`scripts/aws-release.sh`, is a list of these commands, one per region, run with `set -e`
so that the first failure stops it. For your own releases, write an equivalent script
that names your buckets and regions.

**Each region's release is self-contained.** The template published to a region points
at the code and nested templates in that same region's bucket, so a stack created from
one region's template never reads another region's bucket. Publish every region you
advertise; a region that was not published cannot be deployed.

### What lands in each bucket

`<VERSION>` is the contents of the repository's `VERSION` file.

| Key | Changes | What reads it |
|---|---|---|
| `<prefix>/idp-main.yaml` | Overwritten by every release | Launch Stack buttons, and `idp-cli deploy` (see below) |
| `<prefix>/idp-main_<VERSION>.yaml` | Written once per version | Anyone who wants to deploy or upgrade to that exact version, such as the `## Templates` links in `CHANGELOG.md` |
| `<prefix>/idp-main-latest.json` | Overwritten by every release | The Web UI's "update available" indicator in deployed stacks |
| `<prefix>/<VERSION>/…` | Written once per version | CloudFormation while a stack deploys: nested and pattern templates, the image layout under `images/` that each stack copies its images from, the Web UI bundle, the configuration library and samples |
| `<prefix>/extensions/<id>/…` | Not versioned | The feature platform's extension catalog |

`idp-main.yaml` and `idp-main-latest.json` are the keys a CloudFormation deployment
follows. A release also overwrites `<prefix>/idp-headless.yaml` and, for the Terraform
modules, `<prefix>/terraform/idp-terraform-latest.json` and
`<prefix>/terraform/idp-terraform-headless-latest.json` and the versions index beside
each. Those are the keys that move when you publish or roll back; everything under
`<prefix>/<VERSION>/` is written once.

`idp-cli deploy` does not take a bucket from configuration. When it is not given a
template, it uses the URLs in `TEMPLATE_URLS` in `lib/idp_cli_pkg/idp_cli/cli.py`, which
name the floating `idp-main.yaml` key in each region. To make `idp-cli deploy` use your
releases by default, change those URLs; otherwise pass your template with
`--template-url`.

### What the publisher writes into the template

While packaging, the publisher replaces tokens in `template.yaml`:

- `<VERSION>` becomes the `VERSION` file's contents. The published template's
  `Description` line ends with `(v<VERSION>)`, which is the quickest way to confirm which
  build an object is.
- The artifact bucket and prefix tokens become that region's bucket and
  `<prefix>/<VERSION>`, which is how a deployed stack finds its own code.
- The public-artifacts bucket and prefix tokens become the defaults of the
  `PublicArtifactsBucket` and `PublicArtifactsPrefix` stack parameters, which tell a
  deployed stack where to look for `idp-main-latest.json`. See
  [Version Update Indicator](./version-update-indicator.md).

## 1. Preconditions

### 1.1 Branch and tree state

- **`VERSION` must be a final version**, such as `1.2.3`, not `1.2.3.dev1` or
  `1.2.3rc1`. The publisher accepts any string and will publish a development version as
  a real release, with that string in every key. Check it by hand with `cat VERSION`.
- Set the version with `make version V=<x.y.z>`. It validates the version, then rewrites
  `VERSION`, the 9 package version files, the seller entitlement service template's
  version, the project's own entry in `lib/idp_common_pkg/uv.lock` and the solution
  profile manifest's `version`: 13 paths in all,
  which it lists when it finishes. Do not edit `VERSION` or the lockfile by hand. The
  lockfile line matters because `make setup` and every CI job that builds the Python
  environment run `uv export --locked`, which refuses a lockfile whose project version
  disagrees with `pyproject.toml`. If any step fails, the files
  stamped before it keep the new version; fix the cause and re-run the same command,
  which is safe to repeat.
- `CHANGELOG.md` should have its `[Unreleased]` section turned into a section for the new
  version, with the template URLs for each region you publish. The procedures are in
  `.claude/skills/prepare-changelog/SKILL.md` and `.claude/skills/cut-release-changelog/SKILL.md`.
  The URLs return 404 until the publish completes.
- **The threat model must have been re-reviewed against the version you are releasing.**
  `make check-threat-model-currency`, which `make lint` and both CIs run, fails when the
  `Last reviewed against version` field in `security/threat-modeling/README.md` is more
  than one release behind `VERSION`. The release's last step bumps `develop` to the next
  `.dev1` version, and a model last reviewed against the previous release is then two
  behind, which turns every branch and the nightly red. Do the review before you stamp
  the version, following "Re-reviewing for currency" in
  [the threat model's README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/security/threat-modeling/README.md#re-reviewing-for-currency).
- The working tree must be clean and checked out at the commit you intend to tag. The
  publisher reads the working tree and `./VERSION` relative to the current directory, so
  whatever is checked out is what ships.

### 1.2 Validation before you publish

Run the offline checks on the release commit before publishing: `make lint`,
`make test`, `make typecheck` and `make dep-audit`, and the security scan with
`make srt-setup` followed by `make srt-scan`. Run the scan before you build, because
publishing adds build output to the tree.

Wait, too, for a passing GovCloud test of the release candidate's commit. It is a
manual test that only people on the GovCloud access list can start, so CI asks them
for it in Slack once `VERSION` is stamped and pushed;
[the GovCloud test](#first-a-passing-govcloud-test-of-the-release-candidate) under
Step 5 describes the request and what counts as a pass. `make release` runs Steps 3
to 7 in one command, tag included, so this has to pass before you start it.

The fuller validation programme, including the tiers that deploy the published
template, is described in [Release Validation](./release-validation/README.md) and
`.claude/skills/release-validation/SKILL.md`. Most of its tiers test the published artifact,
so they run after Step 3.

### 1.3 Local toolchain

The publisher checks for `aws`, `sam` (1.129.0 or later) and `uv` on the `PATH`, and for
Python 3.12 or later. It also checks for Docker with a reachable daemon, the buildx
plugin, a docker-container builder named `idp-publish` running BuildKit 0.13 or later
(created if missing, from `BUILDKIT_IMAGE` when that is set), and Node.js 26 or later
with npm. `make check-build-tools` reports the Docker, buildx, Node.js, npm and uv part
of these with the install command for the host, and `make setup-build-tools` installs the buildx plugin for the user and
creates the builder. It also needs tools it does not check for in advance:

- **A Web UI that builds.** The publish builds the Web UI with `npm ci` and
  `npm run build`, and fails if that build fails.
- **`ruff` and `cfn-lint`, at the versions the `Makefile` pins** (`RUFF_VERSION`,
  `CFN_LINT_VERSION`). The publish runs `ruff check`, `ruff format --check` and
  `cfn-lint` on the packaged templates, and fails on findings. It uses the copy on
  `PATH` when its version matches the pin and otherwise runs the pinned version
  through `uv tool run`, which needs network access the first time. When neither
  works the publish fails and names both versions; `--lint off` skips both linters
  explicitly.

Container images are built by the publish, with the Docker toolchain above; a
stack builds nothing when it deploys.

**The release builds the two `dockerfile`-recipe images.** They are the Strands
Decider image (which carries the model's weights) and the Test Set Generator's
container, and both carry their upstream LICENSE and NOTICE files (a build whose
image lacks one is refused). Their build steps run arm64 code, so from an x86_64
release host the publish builds them in an AWS CodeBuild build in the publishing
account (the remote arm64 builder, in
[Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)),
which needs the extra permissions in section 1.4; from an arm64 Linux host it builds
them locally. What that adds:

| | Decider | Test Set Generator |
|---|---|---|
| Build, once per release (the first Region; the others reuse the local image cache, whose key does not depend on the Region) | about 8 minutes in CodeBuild, measured December 2026 | about 3 minutes in CodeBuild |
| Image size, per Region, in the release's image layout | about 2.7 GB | about 0.6 GB |
| CodeBuild charge, per release | about $0.12 at the arm64 large per-minute price in us-west-2 | about $0.05 |

Every image the publish builds, these two included, goes to each release bucket
under `<prefix>/<version>/images/` (one OCI image layout, `images.json` last), and
each function's template pins its image by digest. See
[Deployment](./deployment.md#what-the-publish-uploads-for-the-images).

`IDP_SKIP_DOCKERFILE_IMAGES=1` in the environment leaves the two images out on
purpose: every publish line then prints a warning naming them, and the two
extensions are left out of that release: their templates are not uploaded and the
catalog does not list them. `aws-release.sh` prints which of
the two it is doing before the first publish, and both it and `scripts/release.py`
refuse any other value than an opt-out (`1`, `true`, `yes`, `y`, `on`) or an empty
or false one, so a typo cannot change what the release contains. The CI publish and
the transform deploy test always leave the images out, so a pipeline never runs a
decider build.

### 1.4 Account, credentials and buckets

The identity you publish with needs, on each release bucket: `s3:ListBucket`,
`s3:GetObject`, `s3:PutObject`, and `s3:PutObjectAcl` for a public release. It also
needs `sts:GetCallerIdentity` and `cloudformation:ValidateTemplate`. If the bucket does
not exist yet, the publisher creates it and enables versioning, which needs
`s3:CreateBucket` and `s3:PutBucketVersioning`. It also tries to add a bucket policy
that denies non-TLS requests (`s3:GetBucketPolicy` and `s3:PutBucketPolicy`), and only
prints a warning if it cannot.

**A public release works through object ACLs.** `--public` sets `public-read` on every
object it publishes. For that to work, the bucket must have ACLs enabled (Object
Ownership not set to *Bucket owner enforced*), and its Block Public Access settings must
allow public ACLs. New S3 buckets have both protections on by default, and the publisher
does not change them, so configure each bucket before its first public release. If you
do not, the publish fails at the ACL step, after the uploads.

Use a dedicated bucket for public releases, and confirm which account your shell is
using before publishing:

```bash
aws sts get-caller-identity
```

Environment-variable credentials take precedence over `AWS_PROFILE`, so unset
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN` if you mean to use a
profile.

Enabling versioning on the release buckets is recommended. It lets you recover an
earlier copy of an overwritten key if you ever need to.

**From an x86_64 host, unless `IDP_SKIP_DOCKERFILE_IMAGES=1`**, the identity also
needs what the remote arm64 builder calls: `codebuild:` project and build
actions on its own project, `logs:` actions on its own log group,
`s3:DeleteObject` on the bucket's `idp-remote-arm64-builds/` prefix, and
`iam:PassRole` of its service role to CodeBuild. With that role created in advance
and named in `IDP_REMOTE_ARM64_ROLE_ARN` (the publisher role below sets this up),
that is all; without it the publish creates the role and also needs `iam:` actions
on it and `s3:GetEncryptionConfiguration` on the bucket. The full list is in
[Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder).

**A ready-made role.** `iam-roles/publisher/IDP-Publisher-Role.yaml` is a
least-privilege role holding what a publish calls, the remote builder's part
included, with no IAM write, scoped to one bucket basename in every Region. ⚠️ The
release publishes to two basenames from one command (`aws-release.sh` sends
ca-central-1 to a different bucket basename), so one such role cannot run it; run the
release with an identity granted the permissions above on both basenames, and use the
publisher role for a publish to one basename. A test derives the calls from the
publisher's code, so the role and the code cannot drift; see
[its README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md).

## 2. Ordered steps

### Step 1 — Stamp the version

`.claude/skills/prep-develop-for-release/SKILL.md` runs the threat-model review in 1.1,
Steps 1 and 2 and the checks in 1.2 in one request, and stops before Step 3.

```bash
make version V=<x.y.z>
cat VERSION                      # must print exactly <x.y.z>
git describe --tags --abbrev=0   # should print the previous release tag
```

**Success:** every file the command stamps — `VERSION`, the 9 package version files, the
seller entitlement service template, the lockfile's project entry and the solution profile
manifest — reads `<x.y.z>`, and
the command lists the 13 paths it changed.

### Step 2 — Cut the CHANGELOG

Follow `.claude/skills/prepare-changelog/SKILL.md`, then `.claude/skills/cut-release-changelog/SKILL.md`.
`## [Unreleased]` becomes `## [<x.y.z>]`, followed by a `## Templates` block with one
template URL per region.

```bash
grep -n "^## \[" CHANGELOG.md | head -5              # one section for the new version
grep -n "idp-main_$(cat VERSION).yaml" CHANGELOG.md  # one hit per region you publish
```

**Success:** one versioned template URL per region. They return 404 until Step 3.

Then review the solution profile for the release, following
`.claude/skills/update-solution-profile/SKILL.md`: check the curated files in
`solution-profile/` against the new CHANGELOG section, add the release to
`solution-profile/changes.yaml`, and set `reviewed_for_version` to the version. Once
`VERSION` is final, `make solution-profile-check` (and so `make lint`) applies the
profile contract's release rules and stays red until this is done. See
[Solution Profile](./solution-profile.md).

```bash
make solution-profile-check   # release rules ON, validator "valid", cross-checks passed
```

### Step 3 — Publish the artifacts

From the repository root, with a clean tree on the release commit, run your release
script and keep its log:

```bash
cd <repo root>
mkdir -p scratch
bash <your release script> 2>&1 | tee scratch/release-<x.y.z>.log
echo "exit status: ${PIPESTATUS[0]}"   # zsh: ${pipestatus[1]}
```

With the output piped to `tee`, `$?` is `tee`'s exit status, not the script's, so read
`PIPESTATUS` (or run with `set -o pipefail`).

How the publish behaves:

- **Run it from the repository root.** `--source-dir .` and `./VERSION` are relative to
  the current directory. If you run the script detached or from elsewhere, pass an
  absolute `--source-dir`.
- **The first region builds the images; the others reuse them.** The image build's
  cache keys do not depend on the bucket or the region, so the later publish lines
  build no image and only upload the layout, which takes a few minutes per region at
  the release's size. The SAM packaging of the templates still runs for each region,
  because its checksums include the bucket and region. Every region publishes the same
  `images.json`, which `scripts/release.py` checks after the publish (see
  [§5](#5-post-release-verification-checklist)).
- **Public ACLs are applied at the end of each region's run**, after all of that
  region's uploads.

**Success looks like this for each region:** `✅ All builds completed successfully`, then
`✅ Public ACLs set successfully`, then `✅ All advertised keys are anonymously readable`
(listing each key it checked), then a Deployment Outputs block with the Launch Stack URL
and template URL, then `✅ Done!`.

If the readability check reports `❌` for a key, the publish stops: the objects are
uploaded but are not publicly readable. Check the bucket's Object Ownership and Block
Public Access settings, then run the publish again. A `⚠️ ... UNVERIFIED` result means
the machine could not reach the public S3 endpoint to check. Verify by hand with Step 4
before announcing the release.

### Step 4 — Verify the artifacts are public and correct

Run the checklist in [§5](#5-post-release-verification-checklist) before announcing
anything.

### Step 5 — Tag and push

#### First: a passing GovCloud test of the release candidate

The GovCloud deploy test needs a person on the GovCloud access list to start its
GovCloud part, and only that part waits for them. When a pipeline needs the test,
GitLab starts the GovCloud child pipeline by itself (`govcloud_prepare`), builds the
container images there on a privileged commercial runner, which takes up to two
hours, and only after the build has succeeded posts a request to the CI/CD Slack
channel:

- **The release candidate.** Once `VERSION` is stamped final (Step 1) and pushed to
  `develop`, that pipeline builds the images and posts **GovCloud test needed:
  release candidate** with the reason `release candidate v<x.y.z>`, the commit and a
  link to the GovCloud child pipeline.
- **The release.** When `make release` merges `develop` into `main` and pushes
  `main` (its git phase, which also does Step 5's tagging), the `main` pipeline does
  the same and posts **GovCloud test needed: release** with the reason
  `release v<x.y.z>`, so the released commit is tested as well. GitLab runs no
  pipeline for the tag push, so this is the one post per release. Tagging by hand as
  Step 5 shows pushes no `main`, so it starts no such pipeline.

The request asks a tester to press `govcloud_validation` in that child pipeline. It
deploys, tests and tears down in GovCloud, from the GovCloud runner, as the person
who pressed it. Nothing presses it automatically, and nothing may: no script, bot or
token. Press it within a week of the build, while the built images are kept. If the
image build fails, no request is posted and nothing waits to be pressed; a
**GovCloud integration tests (FAIL)** post says the image build failed. If the
GovCloud part cannot run or complete (for example, when the person pressing the
button is not on the GovCloud runner access list), run the same test by hand from a
host with Docker and GovCloud credentials,
`make transform-deploy-test-govcloud REGION=us-gov-west-1` (see
`.claude/skills/transform-deploy-test/SKILL.md`).

Before tagging, wait for a passing GovCloud test of the release candidate's commit:
the **GovCloud integration tests (PASS)** post from the pipeline, or a pass of the
hand-run test above. The pass must cover the commit you release:
the request goes out once, when `VERSION` turns final, so if `develop` has moved
since, ask again for its head with Run pipeline on `develop` and
`REQUEST_GOVCLOUD_TEST=true`, which builds the images for that commit and then
posts the request. A FAIL is a reason to stop and fix before tagging. With `make release` that means before running it, since it tags as well
(see [1.2](#12-validation-before-you-publish)). The request and the Slack setup it
needs are described in
[CI/CD Automated Test Coverage](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/sdlc/docs/CI_TEST_COVERAGE.md#govcloud-test-request).

#### Then: tag and push

```bash
git tag v<x.y.z>
git push <remote> v<x.y.z>
```

### Step 6 — Create the GitHub Release

Create a release for the tag, using the version as the title and the version's
CHANGELOG section as the body:

```bash
gh release create v<x.y.z> --title "v<x.y.z>" \
  --notes-file <file containing the CHANGELOG section>
```

Publishing the release starts the **Solution profile release asset** workflow
(`.github/workflows/solution-profile-release.yml`), which builds the solution profile
from the tag and attaches `solution-profile-genai-idp-accelerator-<x.y.z>.tar.gz` and
its `.sha256` to the release.

**Success:** `gh release view v<x.y.z> --json assets` lists both files. If the run
failed or did not start, run it for the tag with
`gh workflow run solution-profile-release.yml -f tag=v<x.y.z>`.

### Step 7 — Publish the documentation site

```bash
make docs-deploy
```

This builds the documentation site and pushes it to the repository's `gh-pages` branch.
The documentation workflow in CI only builds the site as a check; it does not publish
it.

**Success:** the GitHub Pages site serves the new content.

### Step 8 — Run the live release-validation battery

Deploy and test the published release as described in
[Release Validation](./release-validation/README.md) and
`.claude/skills/release-validation/SKILL.md`. It covers deploy variants, the `--headless` and
`--govcloud` template transforms, an in-place upgrade from the previous release, API
authorization, security scanning and a benchmark comparison. Expect it to take most of
a working day and to incur Bedrock charges.

## 3. Failure and recovery

### 3.1 The publish fails partway through

**Re-run the same command.** It is safe to repeat:

- The publisher never deletes objects. Anything a failed run uploaded is either
  overwritten by the retry or left unreferenced.
- Build checksums are written only after a successful run, so the retry rebuilds and
  re-uploads whatever did not finish.
- Uploads that already succeeded are cheap to repeat. An image blob whose key already
  exists with the same size is skipped, `images.json` is rewritten only when it changed,
  and the configuration library is uploaded with `aws s3 sync`, which skips unchanged
  files.

If you suspect the build cache, add `--clean-build`, which deletes the checksums and the
image build's caches (the local image layout is kept and refilled).

**Re-run promptly.** `idp-main.yaml` and `idp-main-latest.json` are written before the
ACL step at the end of the run. Until a run completes, the floating template can already
name the new version while some of that version's artifacts are not yet public, and a
Launch Stack in that window fails with access errors.

**If one region fails**, the regions before it are published and the regions after it
are untouched, so the floating template and the update indicator disagree by region.
Re-run the whole script. Regions that already finished cost only their rebuild time.

### 3.2 A published template turns out to be broken

There is no unpublish, and the versioned `idp-main_<VERSION>.yaml` should stay in place:
release notes and validation records link to it.

What you can change are the two keys a release overwrites. **The recommended action is
to re-publish the previous release tag**, which points both keys back at a known-good
version consistently:

```bash
git checkout v<PREV>
cat VERSION                       # must read <PREV>
bash <your release script>
```

This rewrites `idp-main.yaml` and `idp-main-latest.json` in every region to point at
`<PREV>`. The previous version's artifacts are already in each bucket, so this is mostly
rebuild and upload time. A region that never had `<PREV>` published gets a full first
publish. Then publish a patch release with the fix.

If you copy an earlier template over `idp-main.yaml` by hand instead, you must also
rewrite `idp-main-latest.json` in each region. Otherwise every deployed Web UI keeps
offering the broken version as an update. The pointer is a JSON object,
`{"version": "<version>", "templateUrl": "<versioned template URL>"}`, and on a public
release it needs `public-read` or no deployed stack can read it:

```bash
aws s3api put-object-acl --bucket <basename>-<region> \
  --key <prefix>/idp-main-latest.json --acl public-read --region <region>
```

### 3.3 Protecting customers who upgrade

A release is also what existing stacks move to with an in-place update. Two checks
prevent the failures that are hardest to recover from:

- **Before changing a configuration default, confirm the previous release accepts the
  new value.** A failed update rolls back to the previous release's code, which then
  reads configuration written by the new release. A value the old code rejects can leave
  the stack unable to finish its rollback.
- **Validate `config_library/pricing.yaml` before publishing.** It is re-validated during
  both update and rollback, so an invalid file can block both:

  ```bash
  PYTHONPATH=lib/idp_common_pkg python3 -c "import yaml; from idp_common.config.models import PricingConfig; PricingConfig(**yaml.safe_load(open('config_library/pricing.yaml')))"
  ```

A release whose CHANGELOG section has ⚠️ action items also gets a migration page,
`docs/migration-v<previous>-to-v<new>.md`, linked from the section's intro and listed
under Upgrade in the docs site's sidebar, such as
[v0.7.0 → v0.7.1 Migration](./migration-v070-to-v071.md) and
[v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md).

[Troubleshooting](./troubleshooting.md) covers recovering a stack whose update or
rollback has failed.

## 4. What is not automated

No CI job publishes a release. `make release` (`scripts/release.py`, driven by
`.claude/skills/release/SKILL.md`) runs Steps 3 to 7 from a workstation, after preflight
checks, with the GitHub Release kept a draft until the artifacts verify; without it,
every step is run by hand, in this order:

1. `make version V=<x.y.z>`.
2. Preparing and cutting `CHANGELOG.md`.
3. Running the release script. It has no confirmation prompt or dry-run mode, and it
   does not check that `VERSION` is final, that the tree is clean, or which account you
   are using.
4. Tagging and pushing the tag.
5. Creating the GitHub Release.
6. `make docs-deploy`.
7. The live validation battery.

The release script publishes the standard template and, with `--headless`, the
headless Terraform module. The CloudFormation `--headless` and `--govcloud` template
variants are normally generated by `idp-cli deploy --headless` and `idp-cli deploy
--govcloud` at deploy time. The release's `--headless` publish also uploads
`<prefix>/idp-headless.yaml` (a publish with `--govcloud` would upload
`<prefix>/idp-govcloud.yaml`), but without a public ACL, so other accounts cannot read
it unless your bucket policy grants anonymous read; the headless Terraform module is
public. The release does not publish the GovCloud variant.

Marketplace extensions are published separately by their authors with
`idp-feature-cli publish`, under a different prefix so the two cannot collide.

## 5. Post-release verification checklist

Run these as unauthenticated requests from a shell with no AWS credentials. A request
that succeeds without credentials proves the object is public, while a credential in
scope could read a private object and hide the problem. Set `RELEASES` to one
`<region>:<basename>` pair per publish line in your release script, since the
basename can differ from region to region, and `PREFIX` to its `--prefix`:

```bash
V=$(cat VERSION)
for RB in $RELEASES; do
  R="${RB%%:*}"; BASENAME="${RB##*:}"
  B="https://s3.$R.amazonaws.com/$BASENAME-$R/$PREFIX"
  echo "== $R"
  curl -sI "$B/idp-main_$V.yaml"  -o /dev/null -w '  versioned  %{http_code}\n'
  curl -sI "$B/idp-main.yaml"     -o /dev/null -w '  floating   %{http_code}\n'
  curl -s  "$B/idp-main-latest.json"; echo
  curl -s  "$B/idp-main_$V.yaml" | grep -m1 '^Description:'
  curl -s  "$B/$V/images/images.json" | sha256sum | sed 's/^/  images.json /'
  # The content-addressed copy the templates name; the same bytes, so the same hash.
  curl -s  "$B/idp-main_$V.yaml" | grep -m1 -o 'images/manifests/sha256-[0-9a-f]*\.json' | sed 's/^/  ManifestKey /'
  # The two Terraform modules' pointers, the standard one and the headless one.
  curl -s  "$B/terraform/idp-terraform-latest.json"; echo
  curl -s  "$B/terraform/idp-terraform-headless-latest.json"; echo
done
```

- [ ] The versioned template returns **200** in every region.
- [ ] The floating `idp-main.yaml` returns **200** in every region.
- [ ] `idp-main-latest.json` reads `{"version": "<VERSION>", "templateUrl": …}`, with
      that region's own bucket in `templateUrl`, in every region.
- [ ] The versioned template's `Description:` line ends with `(v<VERSION>)`.
- [ ] `images.json` under the versioned prefix has the same SHA-256 in every region
      (`scripts/release.py` checks this too, and reports a difference as a problem).
- [ ] `idp-terraform-latest.json` and `idp-terraform-headless-latest.json` each read
      `{"version": "<VERSION>", "moduleUrl": …}`, with the zip under that region's own
      `<prefix>/<VERSION>/terraform/`, in every region (`scripts/release.py` checks
      both, and that each zip and versions index is anonymously readable).
- [ ] The template URLs in the new `CHANGELOG.md` section resolve:
      ```bash
      grep -oE "https://s3[^\`]*idp-main_$(cat VERSION)\.yaml" CHANGELOG.md \
        | xargs -n1 -I{} curl -sI {} -o /dev/null -w '%{http_code} {}\n'
      ```
- [ ] A test stack deploys from the published template.
- [ ] The documentation site serves the new content.
- [ ] The GitHub Release exists, is not a draft, and its body matches the CHANGELOG
      section.
- [ ] The live validation battery has run, per
      [Release Validation](./release-validation/README.md).
