---
title: "Dependency Mirroring for Air-Gapped Builds"
description: "Listing every Python and Node.js dependency for mirroring into an artifact repository"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Dependency Mirroring for Air-Gapped Builds

Generate a complete list of all Python and Node.js dependencies so they can be mirrored into an artifact repository for air-gapped, pre-scanned builds.

## Quick Start

```bash
make dep-manifest
```

Output (gitignored, under `dist/manifests/`):
- `python-packages.txt` — one `name==version` per line; a package appears once per version the repository pins
- `node-packages.txt` — npm-compatible format (`name@version`)

## Publish flags for mirrors and registries

`idp-cli publish` (and the SDK's `publish.build()`) takes one setting per mirror. Each
defaults from the first non-empty standard environment variable listed, so a host or CI
runner already configured for a mirror needs no flag at all. The values are passed to
every tool the publish runs, in that tool's environment, leaving the publishing
process's own environment unchanged: `npm ci` for the UI and the container image builds. All of
them run on the publishing host (or, for two optional images, in the remote arm64
builder described below); a deployed stack builds nothing and downloads no package, so
only the publishing side needs these mirrors.

| Flag | Default (first non-empty) | Used by |
|---|---|---|
| `--python-index-url` | `UV_INDEX_URL`, `PIP_INDEX_URL`, PyPI | `uv pip compile` and `uv pip install` in the image build |
| `--python-extra-index-url` (repeatable) | `UV_EXTRA_INDEX_URL`, `PIP_EXTRA_INDEX_URL` | the same |
| `--npm-registry` | `npm_config_registry`, `NPM_CONFIG_REGISTRY` | every `npm ci` |
| `--node-mirror` | `NODE_MIRROR`, `N_NODE_MIRROR`, `NVM_NODEJS_ORG_MIRROR` | passed as `NODE_MIRROR`, which `scripts/setup_node.sh` reads when it installs Node |
| `--maven-mirror-url` | `MAVEN_MIRROR_URL` | a generated `settings.xml` mounted into the Maven container that builds the DMN engine |
| `--lambda-python-base-image` | `IDP_LAMBDA_PYTHON_BASE_IMAGE`, then the pin | `FROM` of every Python image |
| `--lambda-java-base-image` | `IDP_LAMBDA_JAVA_BASE_IMAGE`, then the pin | `FROM` of the java image |
| `--maven-image` | `IDP_MAVEN_IMAGE`, then the pin | the DMN engine's Maven build |
| `--lambda-adapter-image` | `IDP_LAMBDA_ADAPTER_IMAGE`, then the pin | the Lambda Web Adapter in the chat-stream image |
| `--buildkit-image` | `BUILDKIT_IMAGE`, then the pin | `docker buildx create` of the `idp-publish` builder |
| `--registry-mirror PREFIX=REPLACEMENT` (repeatable) | `IDP_REGISTRY_MIRRORS` (comma-separated) | rewrites any image reference above that starts with `PREFIX` |

The pins are in `images/base-images.lock.json`, each a reference and a `sha256` digest.
An image setting is best given as `<ref>@sha256:<digest>`. A base, Maven or adapter
image given without a digest is pinned when the build starts by asking the registry
for its digest; a BuildKit image given without one is used as given, because it
runs the build rather than entering an image. A registry mirror rewrites the
reference and keeps the digest, so the build pulls exactly the pinned bytes from the
mirror. The image cache keys use the digest and never the reference, so an image
built through a registry mirror is byte-identical to the same image built without
one, and changing only a registry mirror rebuilds nothing.

The Python index and the Maven mirror are different: each is part of the key of
what it resolves (a Python lock, the DMN engine's jar), because another index could
resolve another version. Changing one re-resolves, and gives the same images only if
the new index serves the same packages. A requirement set is otherwise resolved once
per publishing host and reused until its requirements file, the first-party code or
the index changes, or until `idp-cli publish --clean-build`; every pin an image was
built from is listed in its `images.json` record (`lock.pins`).

The Terraform runner image (the `python-terraform` recipe) bundles a Terraform
release and the `hashicorp/aws`, `hashicorp/random` and `hashicorp/time` provider archives, pinned in
`scripts/terraform_binaries.lock.json` (`runner`, `providers` and
`providerArchives`). The publish downloads them from `https://releases.hashicorp.com`,
or from a mirror of that site with the same layout named by the
`IDP_TERRAFORM_RELEASES_URL` environment variable. That setting has no publish
flag. Each archive is used only when its SHA-256 equals the lock's entry and the
lock's entry equals the vendor's published `SHA256SUMS` line for it, so a mirror
can serve only the pinned bytes. A verified archive is cached on the publishing host
and checked against the lock again when it is reused, so a second publish downloads
nothing. The mirror is not part of any cache key: an image built from a mirror is
the same image.

One image is pulled from Docker Hub by default, the BuildKit daemon of the
`idp-publish` builder (`docker.io/moby/buildkit`); the others are on Amazon ECR
Public (`public.ecr.aws`). Where Docker Hub is unreachable or rate-limited, as on many CI
runners, set `BUILDKIT_IMAGE` (or a `docker.io=` registry mirror) to a copy you
host. The builder keeps the image it was created from, so remove it
(`docker buildx rm idp-publish`) after changing this setting. `make setup` and the
publish both create `idp-publish` from `BUILDKIT_IMAGE` when it is set and from the
pin otherwise, and both use an existing builder as it is. The BuildKit version of
the builder is part of every image cache key, so a different BuildKit never reuses
an image another built, but it can produce different digests; remove an older
builder to get the pinned one.

A copy that keeps the digest can be made with `docker buildx imagetools create --tag
<your registry>/buildkit:v0.35.2 docker.io/moby/buildkit:v0.35.2@sha256:<pinned digest>`
(the pinned digest is in the lock file); then set `BUILDKIT_IMAGE` to
`<your registry>/buildkit:v0.35.2@sha256:<pinned digest>`. In this repository's CI the
setting is read from:

- GitHub Actions: the repository variables `BUILDKIT_IMAGE` and `IDP_REGISTRY_MIRRORS`,
  passed to the `images_smoke` job;
- GitLab CI: project variables of the same names, which every job receives, including
  `images_smoke` and `govcloud_deploy`;
- the SDLC deployment pipeline (`scripts/sdlc/cfn/codepipeline-s3.yml`): the
  `BuildKitImage` parameter, exported to its CodeBuild project as `BUILDKIT_IMAGE`.

Left unset, each is empty and the pin applies.

The first-party wheels (`lib/*`) are built with the build backend pinned, with
hashes, in `images/build-constraints.txt` (setuptools, wheel and packaging). A
private Python index must serve those exact files.

### The remote arm64 builder and mirrors

Where the publishing host cannot run an image's arm64 build steps, the publish builds
that image in an AWS CodeBuild arm64 build in the publishing account (see
[Deployment](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder)).
That build uses the same settings as a local one: the BuildKit image after
`--buildkit-image` and any `--registry-mirror`, and the base image pins after their
overrides and mirrors, so it pulls the same bytes from the same mirror. Its network is
CodeBuild's, not the publishing host's: CodeBuild runs it outside any VPC, so a mirror
reachable only inside your network is not reachable from it. A mirror in a private
Amazon ECR registry (a repository holding copies, or a pull-through cache rule such
as one for `public.ecr.aws`) works there: the build signs in to each private ECR
registry an image reference names, and its role is granted pull, and pull-through
import, on those repositories: per build when the publish manages the role, or on
the repositories named in `RemoteArm64BuilderMirrorRepositoryArns` when
`iam-roles/publisher` created it. Sign in to the same registry
on the publishing host too (`aws ecr get-login-password | docker login ...`), for the
local builds. A mirror that needs other credentials is pulled anonymously and does
not work there. Copying the pinned BuildKit image into your own ECR repository with
`docker buildx imagetools create` keeps its digest and avoids Docker Hub's anonymous
pull limits, which CodeBuild's shared addresses can reach. The package downloads the
image's own Dockerfile makes (the decider's from GitHub, the Hugging Face Hub, PyPI and
the PyTorch index) are not redirected by these settings, locally or remotely. Where
CodeBuild cannot reach those sources, build these images on an arm64 host that can,
or leave them out with `IDP_SKIP_DOCKERFILE_IMAGES=1`.

A requirements file of a Lambda function may list requirements only: an index option
(`--index-url`, `--extra-index-url`), an include (`-r`, `-c`) or an editable install
in one is refused, so every image resolves against the same indexes.

## Prerequisites

| Tool | Purpose | Install |
|------|---------|---------|
| Python 3.12+ | Parses pyproject.toml files | System or pyenv |
| [uv](https://docs.astral.sh/uv/) | Resolves Python dependency tree | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| [jq](https://jqlang.github.io/jq/) | Parses package-lock.json files | `brew install jq` / `apt install jq` |

## Output Format

**Python** (`python-packages.txt`):
```
boto3==1.42.0
jsonschema==4.25.1
pydantic==2.12.0
...
```

**Node** (`node-packages.txt`):
```
@aws-amplify/ui-react@6.7.1
react@18.3.1
vite@6.2.2
...
```

## CI Integration

The GitHub Actions workflow (`.github/workflows/generate-dep-manifest.yml`) runs automatically when dependency files change on `main`, or manually via `workflow_dispatch`.

Download manifests from the workflow run's **Artifacts** section (retained 90 days).

## Artifact Repository Setup

The manifests are designed to work with any artifact repository manager (JFrog Artifactory, AWS CodeArtifact, Sonatype Nexus, Azure Artifacts, etc.). Below are examples using a generic remote/virtual repository pattern.

### Python (PyPI)

1. Create a **remote repository** that proxies PyPI:
   - Package Type: PyPI
   - Upstream URL: `https://pypi.org`
   - (Optional) Set inclusion patterns from the manifest

2. Bulk-cache all packages, one line at a time:
   ```bash
   grep -v '^#' dist/manifests/python-packages.txt | while IFS= read -r pkg; do
       [ -n "$pkg" ] && pip download --no-deps --dest /tmp/cache \
           --index-url https://your-repo-manager/api/pypi/pypi-remote/simple "$pkg"
   done
   ```
   Do not pass the file to `pip install -r`. It lists every version the
   repository pins, so a package pinned at two versions (in a lockfile and in a
   Lambda's `requirements.txt`, say) appears twice, and pip refuses a
   requirements file naming two versions of one package.

3. Configure pip for air-gapped builds:
   ```ini
   # ~/.pip/pip.conf
   [global]
   index-url = https://your-repo-manager/api/pypi/pypi-virtual/simple
   trusted-host = your-repo-manager
   ```

### Node (npm)

1. Create a **remote repository** that proxies npmjs:
   - Package Type: npm
   - Upstream URL: `https://registry.npmjs.org`

2. Bulk-cache packages:
   ```bash
   while IFS= read -r pkg; do
       npm pack "$pkg" --registry=https://your-repo-manager/api/npm/npm-remote/ 2>/dev/null
   done < dist/manifests/node-packages.txt
   ```

3. Configure npm for air-gapped builds:
   ```ini
   # .npmrc
   registry=https://your-repo-manager/api/npm/npm-virtual/
   ```

### Vendored Packages

Every Node dependency resolves from the npm registry except the Web UI's `xlsx`,
and that one needs nothing from a mirror. SheetJS publishes its maintained builds
on its own CDN rather than on the registry, so `xlsx` 0.20.2 is committed to the
repository as `src/ui/vendor/xlsx-0.20.2.tgz` and installed from there as a `file:`
dependency. Its source, licence and checksums are in `src/ui/vendor/PROVENANCE.md`.

`xlsx@0.20.2` is still listed in `node-packages.txt`, so the dependency audit checks
it against OSV like every other package. The registry has no 0.20.2, so the
`npm pack` loop above fails for that one line; that is expected, and nothing needs
the package from the mirror.

## How It Works

The script (`scripts/generate-dep-manifest.sh`):

1. **Python**: Parses existing `uv.lock` files for already-resolved packages, records every exact `==` pin in a `requirements.txt` file at its pinned version, then scans `lib/*/pyproject.toml` and the `requirements.txt` files for any remaining packages not covered by the lockfiles and resolves those with `uv pip compile`. Every distinct name and version pair is kept, so a pin that differs from a lockfile's version is listed beside it rather than dropped, and a package one file pins and another asks for loosely is listed at both the pin and the resolved version. Hash-pinned lines (`pip-compile --generate-hashes` output) count as exact pins. Internal packages and path references are filtered out. Lockfiles and requirements files are found with `git ls-files` (tracked files plus untracked files no ignore rule covers), so a gitignored copy such as a staged build tree is not read and a local run reads the same files CI does. The script therefore has to run inside a git checkout.

2. **Node**: Parses every `package-lock.json` file with `jq` to extract every resolved package and version, including the feature-platform UI lockfiles. The lockfiles are found with `git ls-files` in the same way as the Python files, so a new lockfile is included without being listed anywhere. No install step needed.

Generated manifests are never committed — they live under `dist/` (gitignored) and are always regenerated fresh from the current dependency state.
