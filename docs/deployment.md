---
title: "GenAIIDP Deployment Guide"
description: "Build, publish, deploy, and test instructions"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAIIDP Deployment Guide

This guide covers how to deploy, build, publish, and test the GenAI Intelligent Document Processing solution.

## Deployment Options

The GenAI IDP Accelerator can be deployed using either the AWS CloudFormation console (recommended for first-time users) or the IDP CLI (recommended for automation and programmatic deployments).

It can also be deployed with Terraform or OpenTofu, from a module generated from these same CloudFormation templates with every release. Terraform support is experimental; see [Terraform Deployment](./terraform.md) for how to get the module, deploy it from your own configuration or with `idp-cli deploy --terraform`, and what differs from a CloudFormation deployment. Teams moving from the separate `genai-idp-terraform` repository should also read [Migrating from genai-idp-terraform](./terraform-migration.md).

### Administrator Access Requirements

**Important**: Deploying the GenAI IDP Accelerator requires administrator access to your AWS account. However, for organizations that want to enable non-administrator users to deploy and manage IDP stacks, we provide an optional CloudFormation service role approach:

- **For Administrators**: Use the deployment options below with your existing administrator privileges
- **For Delegated Access**: See [iam-roles/cloudformation-management/README.md](../iam-roles/cloudformation-management/README.md) for instructions on provisioning a CloudFormation service role that allows non-administrator users to deploy and maintain IDP stacks without requiring administrator permissions. That role requires an IAM **permissions boundary policy** (`CreatedRolePermissionsBoundaryArn`, no default) and a shared stack-name prefix (`ManagedStackNamePrefix`); the boundary is what stops a delegated deployer from creating a role more powerful than the boundary allows, so the same ARN must be passed to the IDP stack itself as its `PermissionsBoundaryArn`. A separate optional parameter, `ServiceRolePermissionsBoundaryArn`, caps the deployment role itself and must be left blank or set to a wide policy — the two are not interchangeable. It is a deployment role, not a least-privilege one — read the README's "Read This Before Granting the Role" section first, and "Updating an Existing Deployment" if the IDP stack already exists.

For the full breakdown of AWS services and the IAM permission scopes required for deployment and runtime, see [AWS Services and IAM Role Requirements](./aws-services-and-roles.md).

### Option 1: One-Click CloudFormation Console Deployment (Recommended for First-Time Users)

1. Choose your region and click the Launch Stack button:

| Region name | Region code | Launch |
| ----------- | ----------- | ------ |
| US West (Oregon) | us-west-2 | [![Launch Stack](https://cdn.rawgit.com/buildkite/cloudformation-launch-stack-button-svg/master/launch-stack.svg)](https://us-west-2.console.aws.amazon.com/cloudformation/home?region=us-west-2#/stacks/create/review?templateURL=https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/idp-main.yaml&stackName=IDP) |
| US East (N.Virginia) | us-east-1 | [![Launch Stack](https://cdn.rawgit.com/buildkite/cloudformation-launch-stack-button-svg/master/launch-stack.svg)](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/create/review?templateURL=https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/idp-main.yaml&stackName=IDP) |
| EU Central (Frankfurt)      | eu-central-1   | [![Launch Stack](https://cdn.rawgit.com/buildkite/cloudformation-launch-stack-button-svg/master/launch-stack.svg)](https://eu-central-1.console.aws.amazon.com/cloudformation/home?region=eu-central-1#/stacks/create/review?templateURL=https://s3.eu-central-1.amazonaws.com/aws-ml-blog-eu-central-1/artifacts/genai-idp/idp-main.yaml&stackName=IDP) |
| Canada (Central)      | ca-central-1   | [![Launch Stack](https://cdn.rawgit.com/buildkite/cloudformation-launch-stack-button-svg/master/launch-stack.svg)](https://ca-central-1.console.aws.amazon.com/cloudformation/home?region=ca-central-1#/stacks/create/review?templateURL=https://s3.ca-central-1.amazonaws.com/aws-bigdata-blog-replica-ca-central-1/artifacts/genai-idp/idp-main.yaml&stackName=IDP) |

2. Review the template parameters and provide values as needed
3. Check the acknowledgment box and click **Create stack**
4. Wait for the stack to reach the `CREATE_COMPLETE` state (10-15 minutes)

> **Note**: When the stack is deploying for the first time, it will send an email with a temporary password to the address specified in the AdminEmail parameter. You will need to use this temporary password to log into the UI and set a permanent password.

> **Also confirm the alerts subscription.** The stack subscribes the same
> `AdminEmail` address to the CloudWatch alerts topic, so a **second** email
> arrives titled *"AWS Notification - Subscription Confirmation"*. Until someone
> clicks its confirmation link the subscription stays in `PendingConfirmation`
> and **no alarm notification is delivered** — the alarms still fire, they just
> reach nobody, and nothing about the deployment reports a problem. See
> [Who receives the alerts](./monitoring.md#who-receives-the-alerts) for how to
> check the status and how to alert a team or a pager rather than one mailbox.

---

### Option 2: CLI-Based Deployment (Recommended for Automation)

For programmatic deployment, updates, and batch processing, use the IDP CLI.

#### Install the CLI

`make setup-venv` needs [`uv`](https://docs.astral.sh/uv/) on `PATH`: it reads the dependency lock, so the installed versions are the ones CI tests.

```bash
make setup-venv
source .venv/bin/activate
```

#### Deploy a New Stack

```bash
idp-cli deploy \
    --stack-name my-idp-stack \
    --admin-email your.email@example.com \
    --max-concurrent 100 \
    --wait
```

**What this does:**
- Creates all CloudFormation resources (~120 resources)
- Waits for deployment to complete (10-15 minutes)
- Sends email with temporary admin password
- Subscribes the same address to the CloudWatch alerts topic — this needs a
  confirmation click before any alarm notification is delivered, see
  [Who receives the alerts](./monitoring.md#who-receives-the-alerts)
- Returns stack outputs including Web UI URL and bucket names

#### Deploy with Custom Configuration

```bash
# Deploy with local config file (automatically uploaded to S3)
idp-cli deploy \
    --stack-name my-idp-stack \
    --admin-email your.email@example.com \
    --custom-config ./config_library/unified/bank-statement-sample/config.yaml \
    --wait
```

#### Update an Existing Stack

```bash
# Update configuration
idp-cli deploy \
    --stack-name my-idp-stack \
    --custom-config ./updated-config.yaml \
    --wait

# Update parameters
idp-cli deploy \
    --stack-name my-idp-stack \
    --max-concurrent 200 \
    --log-level DEBUG \
    --wait
```

**Benefits of CLI deployment:**
- Scriptable and automatable
- Version-controlled deployments
- Rapid iteration for configuration testing
- Integration with CI/CD pipelines
- No manual console clicking required

**For complete CLI documentation**, see [IDP CLI Documentation](./idp-cli.md).

---

## Option 3: Build and Deploy from Source Code


### Dependencies

You need to have the following packages installed on your computer:

1. bash shell (Linux, MacOS, Windows-WSL)
2. aws (AWS CLI)
3. [sam (AWS SAM)](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html)
4. Python 3.12 or 3.13 (the `idp_common`, `idp_sdk` and `idp_cli` packages declare `>=3.12,<3.14`)
5. [uv](https://docs.astral.sh/uv/getting-started/installation/) (the publisher refuses to run without it)
6. Python packages: `pip install boto3 rich typer PyYAML botocore setuptools ruff build cfn-lint`
7. **Node.js 26+** and **npm** (the publish script checks the version and builds the web UI with them)
8. **Docker** with a running daemon and the **buildx** plugin. The publish script checks for them, creates a docker-container builder named `idp-publish` if there is none, and requires BuildKit 0.13 or later in it. Set `BUILDKIT_IMAGE` to create the builder from a mirrored BuildKit image. A host that cannot run Docker can publish images another host built; see [Publishing images built on another host](#publishing-images-built-on-another-host-idp_prebuilt_images).

> Run `make check-build-tools` from the repository root to see the build toolchain the publish script needs (Docker, buildx and the `idp-publish` builder, Node.js, npm and uv), with the install command for your host. `make setup` and `make setup-venv` install the buildx plugin for your user and create the builder; Docker itself you install with your system's package manager or Docker Desktop. Deploying an already-published template needs none of these tools.

### Images whose build runs arm64 code (the remote arm64 builder)

Almost every container image the publish builds only stacks files, so an x86_64 workstation builds it for arm64 without running any arm64 code. Two images are different, because their Dockerfiles run commands while they build: the [Decision Model: Strands Decider](./extensions/decision-model-decider.md) image, which compiles llama.cpp and converts and quantizes a model, and the Test Set Generator's AgentCore container, which installs Debian packages. Those are the images of the `dockerfile` recipe, and each one's `image.json` says whether its commands are known to work under QEMU emulation (`"qemuSafe": true`). The generator's are; the decider's are not, because PyTorch crashes under QEMU during the model conversion.

For each such image that is not already in the local build cache, the publish chooses where its commands run:

| Publishing host | Image declared `qemuSafe` | Image not declared `qemuSafe` (the decider) |
|---|---|---|
| arm64 Linux | built locally, natively | built locally, natively |
| x86_64 with QEMU registered for arm64 | built locally under QEMU (slow) | built in **AWS CodeBuild** in your account |
| x86_64 without QEMU | built in **AWS CodeBuild** in your account | built in **AWS CodeBuild** in your account |

`--remote-arm64-builder` changes that choice; it defaults from `IDP_REMOTE_ARM64_BUILDER`, then `auto`:

- `auto` (the default): as in the table.
- `always`: build every such image in CodeBuild, even on an arm64 host.
- `never`: never use CodeBuild. Where the table says CodeBuild, the publish stops with an error that names the image, the reason and the alternatives. It does not skip the image silently.

To leave those images out on purpose, set `IDP_SKIP_DOCKERFILE_IMAGES=1`. A warning names the images left out, and the publish then leaves out the two extensions that use them as well: their other images are not built, their templates are not uploaded and the published extension catalog does not list them, so the catalog never lists an extension whose image the publish did not build. The rest of the publish is unaffected. The project's own release publish (`scripts/aws-release.sh`) builds both images, and uploads them to every release bucket with the rest of the image layout, unless it is run with `IDP_SKIP_DOCKERFILE_IMAGES=1`; the CI publish always sets it.

**What the CodeBuild build is.** It runs in the account and Region you publish to, and only while the publish is building that image. Nothing is built in, or added to, the stack you deploy. The publish:

1. creates, the first time, a CloudWatch Logs group `/aws/codebuild/idp-publish-arm64` (14-day retention), an IAM role `idp-publish-arm64-<region>` that only that CodeBuild project can assume, and a CodeBuild project `idp-publish-arm64` on an arm64 compute type (`BUILD_GENERAL1_LARGE`, the `aws/codebuild/amazonlinux-aarch64-standard:3.0` image, privileged so that it can run BuildKit). Later publishes find them by name and update them in place. Each carries the tag `idp:remote-arm64-builder`, and the publish refuses to use or change a project, role or log group of that name without that tag;
2. uploads the image's build context (the pinned upstream source or the checkout directory, and any named contexts) to `s3://<artifacts bucket>/idp-remote-arm64-builds/<build>/input/`;
3. starts one build, which runs the same `docker buildx build` command a local build runs, with the same pinned BuildKit image, build arguments and base image pins (after your `--buildkit-image` and `--registry-mirror` settings), and exports the image as an OCI tarball to `.../output/`;
4. prints the build's log as it runs, each line prefixed `[codebuild <image key>]`, and, when it succeeds, downloads the tarball, checks its SHA-256 against the one the build reported, imports it into the local image layout and checks the manifest digest. `images.json` and the template digests are then exactly as if the image had been built on an arm64 host;
5. deletes the staged objects, whether the build succeeded or not, and stops the build if the publish is interrupted or another image fails to build (the publish then fails, so the remote image would not be used).

A failed build stops the publish with the CodeBuild build id, the failed phase, the last lines of its log and the log group and stream that hold the rest. The build's timeout is the image's `timeoutMinutes` (at most CodeBuild's 36 hours); the decider took about 8 minutes end to end on the default compute type in December 2026 (7 minutes of build time), and the Test Set Generator about 3. The role can write only its own log group, read only `.../input/` objects and write only `.../output/` objects under `idp-remote-arm64-builds/` of the artifacts buckets it was used with; it has no other permission, except two it is given when a build first needs them, and keeps afterwards: the use of the artifacts bucket's customer managed KMS key through S3, when the bucket is encrypted with one (the publish reads the bucket's default encryption; the key's policy must let the role use it, which a key policy delegating to IAM does), and pull from the private ECR repositories a build's images come from, when a registry mirror points there (with `ecr:GetAuthorizationToken`, which takes no resource). It cannot list the bucket, so one build cannot find another build's objects (each build's key carries 128 random bits). The publish's checks of the downloaded image's SHA-256 and manifest digest against the build's own report catch a truncated or corrupted transfer, not a build that replaced both. Anyone with `codebuild:StartBuild` on the project can run a buildspec of their own as that role, so grant it only to identities that publish. Set `IDP_REMOTE_ARM64_BUILDER_NAME` to use another name, `IDP_REMOTE_ARM64_COMPUTE_TYPE` for another arm64 compute type, and `IDP_REMOTE_ARM64_PERMISSIONS_BOUNDARY` to an IAM managed policy ARN where your account requires a permissions boundary on every role it creates (the publish then sets it on the role, and needs `iam:PutRolePermissionsBoundary` to set it on an existing one). The role keeps one small inline policy per artifacts bucket it is used with; if it ever reaches IAM's size limit, the publish says so and the `delete` command below resets it. To remove the project, role and log group (only those tagged as the builder's), run:

```bash
python -m idp_sdk._core.remote_arm64_builder delete --region <region> [--bucket <artifacts bucket>]
```

`--bucket` also deletes any staged objects an interrupted publish left behind and aborts any unfinished upload there; an object it cannot delete is reported as an error. The command needs `codebuild:DeleteProject`, `iam:ListRolePolicies`, `iam:DeleteRolePolicy`, `iam:DeleteRole` and `logs:DeleteLogGroup`, and with `--bucket` also `s3:ListBucket`, `s3:ListBucketMultipartUploads` and `s3:AbortMultipartUpload`.

**A role you create instead.** The publish creates and maintains the builder's role itself only when it may write IAM. To publish with no IAM write permission, create the role in advance with fixed policies, which [`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md) does (its `RemoteBuilderRoleArn` output), and set `IDP_REMOTE_ARM64_ROLE_ARN` to its ARN. The publish then uses it as it is and makes no IAM call: it needs only `iam:PassRole` of that role to CodeBuild, the bucket key and mirror repositories are granted by the role's own policies, and `delete` leaves the role alone.

**What it needs.** With the default `auto`, a publish from an x86_64 host that is not told to leave these images out now depends on this, whether or not you install the two extensions; set `IDP_SKIP_DOCKERFILE_IMAGES=1` if you do not need them. The identity you publish with needs, in that account, on the builder's own resources: `codebuild:BatchGetProjects`, `CreateProject`, `UpdateProject`, `StartBuild`, `BatchGetBuilds` and `StopBuild`; `logs:CreateLogGroup`, `TagResource`, `ListTagsForResource`, `PutRetentionPolicy` and `FilterLogEvents`; `s3:PutObject`, `GetObject` and `DeleteObject` under `idp-remote-arm64-builds/` of the artifacts bucket; and `iam:PassRole` of the builder's service role to `codebuild.amazonaws.com`. That role can come from either of two places. **Created in advance** (recommended): [`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md) creates it with fixed policies, together with a least-privilege publisher role that holds what a publish calls and no IAM write; set `IDP_REMOTE_ARM64_ROLE_ARN` to its ARN and the publish makes no IAM call. **Created by the publish**, when `IDP_REMOTE_ARM64_ROLE_ARN` is unset: the identity also needs `iam:GetRole`, `CreateRole`, `TagRole`, `UpdateAssumeRolePolicy` and `PutRolePolicy` on that role (and `PutRolePermissionsBoundary` with `IDP_REMOTE_ARM64_PERMISSIONS_BOUNDARY`), `s3:GetEncryptionConfiguration` on the bucket, and `kms:DescribeKey` when the bucket's default key is named by alias or id. An identity that may create and edit roles can grant itself anything, which is why the first is recommended. A denied call stops the publish naming these lists and both remedies. The build itself needs outbound internet access from CodeBuild (it runs outside any VPC) to everything the image's Dockerfile downloads, for the decider `github.com`, `huggingface.co`, `public.ecr.aws`, PyPI and the PyTorch package index, and to Docker Hub for the BuildKit image unless `--buildkit-image` or a `docker.io=` registry mirror points elsewhere. In an environment where CodeBuild cannot reach those or a mirror of them, publish these images from an arm64 host that can, or leave them out with `IDP_SKIP_DOCKERFILE_IMAGES=1`. The CodeBuild charge is per build minute of the arm64 compute type; see [AWS CodeBuild pricing](https://aws.amazon.com/codebuild/pricing/).

**The build's own steps cannot reach the build's credentials.** A Dockerfile's `RUN` steps run in BuildKit containers on Docker's bridge inside the CodeBuild build. Before it creates the builder, the build installs firewall rules that reject their traffic to the CodeBuild container credentials endpoint (`169.254.170.2`) and the instance metadata service (`169.254.169.254`, and `fd00:ec2::254` where Docker's bridge carries IPv6), and it refuses to build if it cannot install the IPv4 rules. Measured in December 2026: without the rules a `RUN` step reached the credentials endpoint (though not the path that serves this build's credentials, which it is not told), and with them it reaches neither address, while its internet access and the build's own S3 and ECR calls are unaffected.

The cache key of an image does not depend on where it was built, so a second publish from the same checkout, including one for another Region, reuses an image the remote builder built and starts no build. The BuildKit version in that key is the local `idp-publish` builder's; the remote build always uses the pinned BuildKit image (after your overrides), which is the image `idp-publish` is created from, so the two differ only for a builder created from another image.

### Publishing images built on another host (`IDP_PREBUILT_IMAGES`)

The publish builds its container images with BuildKit, so it needs a Docker daemon. A host that cannot run one, such as a CI runner whose containers are not privileged, can publish images that a host with Docker built from the same checkout. The images are the same in every partition and Region, so they can be built anywhere.

On the host with Docker, from the repository root, with the same `IDP_SKIP_DOCKERFILE_IMAGES` setting and mirror variables the publish will have:

```bash
python3 -m idp_sdk._core.prebuilt_images_cli build
```

That builds exactly the images a publish of this checkout would build into `.aws-sam/images/oci`, the publish's own layout directory, and writes `prebuilt-images.json` beside `images.json`. It calls no AWS API. Copy that directory to the publishing host, together with two directories of the build's cache that the publish's third-party scan reads to identify the components of jar and Terraform images, `.aws-sam/images/work/cache/maven-repository` and `.aws-sam/images/work/cache/terraform/archives`. Keep them at the same place relative to the layout: the publish reads them from the `work` directory beside the layout directory, and warns when they are missing. Then publish (or `idp-cli deploy --from-code`) with `IDP_PREBUILT_IMAGES` naming the layout:

```bash
IDP_PREBUILT_IMAGES=$PWD/.aws-sam/images/oci idp-cli publish --source-dir . --region us-gov-west-1
```

With the variable set, the publish does not check Docker, buildx or the `idp-publish` builder, and builds no image. It still needs Node.js and npm, for the web UI. Before it uploads anything it checks the layout against its own checkout, and fails, naming each problem, if any of these does not hold: the layout holds exactly the images this publish needs, with the same recipe and source directory; it was built with the same `IDP_SKIP_DOCKERFILE_IMAGES` setting; each image's source directory, the `lib/` packages its requirements name, `images/base-images.lock.json` and the image build's recipe versions are unchanged; and every image's blobs are present and hash to their names. A mismatch is never repaired by building the image, so the publish either uses the layout as it is or stops. `python3 -m idp_sdk._core.prebuilt_images_cli verify --layout <directory>` runs the same check on its own.

After the check, the publish treats the layout as it treats one it built. The third-party notice step scans it, refuses an image holding something no published image may hold, and adds each image's notice as its last layer, in place; the sources step checks the images against `third-party-sources.json` and publishes their sources; and the release notice, with its strict mode, is generated from the same scan. Because the notice layers rewrite `images.json`, a layout serves one publish: a second publish from the same directory is refused by the check, so copy the built layout again for it.

The check does not cover everything the build's own cache key covers. It cannot see the BuildKit version, the bytecode compiler's version, or the third-party dependency versions the package index resolved at build time, and it does not compare the mirror settings, so build the layout from the same commit, with the same settings, shortly before you publish it. This repository's GovCloud deploy test builds its layout on a commercial runner in the same pipeline as the deploy for that reason.

For guidance on setting up a development environment, see:

- [Development Environment Setup Guide on Linux](./setup-development-env-linux.md)
- [Development Environment Setup Guide on macOS](./setup-development-env-macos.md)
- [Development Environment Setup Guide on Windows (WSL)](./setup-development-env-WSL.md)

Copy the repo to your computer. Either:

- Use the git command to clone the repo, if you have access
- OR, download and expand the ZIP file for the repo, or use the ZIP file that has been shared with you

### Option A: IDP CLI `--from-code` (Recommended)

The easiest way to build, publish, and deploy from source in a single command is using the IDP CLI with the `--from-code` option. This builds all artifacts, publishes them to S3, and deploys the CloudFormation stack — all in one step.

#### Install the CLI

`make setup-venv` needs [`uv`](https://docs.astral.sh/uv/) on `PATH`: it reads the dependency lock, so the installed versions are the ones CI tests.

```bash
make setup-venv
source .venv/bin/activate
```

#### Deploy a New Stack from Source

```bash
idp-cli deploy \
    --stack-name my-idp-dev \
    --from-code . \
    --admin-email your.email@example.com \
    --wait
```

#### Update an Existing Stack from Source

```bash
idp-cli deploy \
    --stack-name my-idp-dev \
    --from-code . \
    --wait
```

**What `--from-code` does:**
- Builds every Lambda container image, the SAM templates and the UI
- Publishes all artifacts to an S3 bucket in your account
- Creates or updates the CloudFormation stack with the newly published template
- With `--wait`, monitors the deployment until completion

> **Tip**: Use `--from-code` for development and testing iterations. For production deployments from pre-published templates, use `--template-url` instead (see [Option 2: CLI-Based Deployment](#option-2-cli-based-deployment-recommended-for-automation)).

**For complete CLI documentation**, see [IDP CLI Documentation](./idp-cli.md).

---

### Option B: Publish Templates + Deploy Separately

If you prefer to publish artifacts first and then deploy as a separate step, use `idp-cli publish` to build and publish, then deploy using the AWS CloudFormation console or CLI.

#### Step 1: Build and Publish with `idp-cli publish`

```bash
idp-cli publish --source-dir . --region <region> [--bucket-basename <bucket>] [--prefix <prefix>] [--verbose] [--no-validate] [--clean-build] [--max-workers N]
```

**Parameters:**

- `--source-dir`: Path to the IDP project root directory (default: `.`)
- `--region`: AWS region for deployment (e.g., `us-east-1`)
- `--bucket-basename`: (Optional) S3 bucket basename for artifacts (auto-generated if not provided)
- `--prefix`: (Optional) S3 key prefix for artifacts (default: `idp-cli`)
- `--verbose` or `-v`: (Optional) Enable detailed error output for debugging build failures
- `--clean-build`: (Optional) Force a clean rebuild of all artifacts
- `--max-workers N`: (Optional) Number of parallel build workers
- `--headless`: (Optional) Also generate a **headless (no-UI) template variant**. Useful for API-only / pipeline integrations. See [Headless Deployment](./headless-deployment.md).
- `--govcloud`: (Optional) Also generate a **GovCloud template variant** that keeps the full Web UI: removes all `AWS::CloudFront::*` resources and Lambda Function URLs (unavailable in GovCloud) and forces API Gateway UI hosting. Mutually exclusive with `--headless`. See [GovCloud Deployment](./govcloud-deployment.md).

**Example:**

```bash
idp-cli publish --source-dir . --region us-east-1
```

With custom bucket and prefix:

```bash
idp-cli publish --source-dir . --bucket-basename idp-1234567890 --prefix idp --region us-east-1
```

The publish command:

- Checks your system dependencies for required packages
- Builds every Lambda function's container image (arm64) into one local OCI image layout, `.aws-sam/images/oci`
- Uploads that layout to the artifacts bucket under `<prefix>/<version>/images/`, before any template (see [What the publish uploads for the images](#what-the-publish-uploads-for-the-images))
- Builds the SAM templates and stamps each function's image digest into them
- Packages and uploads the UI
- Publishes all templates and assets to an S3 bucket (auto-created if it doesn't exist)

When completed, the command displays:

- The CloudFormation template's S3 URL
- A 1-click URL for launching the stack creation in the CloudFormation console

> **Note**: `idp-cli publish` requires Docker with buildx and Node.js 26 or later on your workstation (see [Dependencies](#dependencies)). The publish builds the Lambda container images (two optional ones possibly in an AWS CodeBuild build in your account, as described in [Images whose build runs arm64 code](#images-whose-build-runs-arm64-code-the-remote-arm64-builder)); the CloudFormation stack deployment builds nothing.

**Troubleshooting Build Issues:**
If the build fails, use the `--verbose` flag to see detailed error messages:

```bash
idp-cli publish --source-dir . --region us-east-1 --verbose
```

This will show:

- Exact SAM build commands being executed
- Complete error output from failed builds
- Python version compatibility issues
- Missing dependencies or configuration problems

#### Step 2: Deploy using AWS CloudFormation

**Recommended: Deploy using the CloudFormation console**

For your first deployment, use the `1-Click Launch URL` provided by the publish script. This lets you inspect the available parameter options in the console.

**CLI Deployment:**

For scripted/automated deployments, use the AWS CLI:

```bash
aws cloudformation deploy \
  --region <region> \
  --template-file <template-file> \
  --s3-bucket <bucket-name> \
  --s3-prefix <s3-prefix> \
  --capabilities CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides AdminEmail=<your-email> \
  --stack-name <your-stack-name>
```

Or to update an already-deployed stack:

```bash
aws cloudformation update-stack \
  --stack-name <your-stack-name> \
  --template-url <template URL output by publish script, e.g. https://s3.us-east-1.amazonaws.com/blahblah.yaml> \
  --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND \
  --region <region> \
  --parameters ParameterKey=AdminEmail,ParameterValue="<your-email>"
```

> **Note**: The legacy `publish.py` script is deprecated. Use `idp-cli publish` for all new deployments.

---

### Processing Mode

The solution deploys a **Unified Pattern** that supports both Blueprint and pipeline processing modes. The processing mode is controlled at runtime by the `use_aws_blueprints` configuration flag (set via the UI), not at deployment time.

- **Pipeline mode** (`use_aws_blueprints: false`, default) — Textract OCR → Bedrock Classification → Bedrock Extraction → Assessment → Rule Validation → Review Routing → Summarization
- **Blueprint mode** (`use_aws_blueprints: true`) — an AWS managed blueprint service for end-to-end processing, Bedrock Data Automation or [Amazon Textract Insights](./textract-insights.md) as `blueprint_service` chooses → Rule Validation → Review Routing → Summarization

#### OCR projects created at deploy time

In the commercial partition the stack creates two OCR projects that two optional OCR backends use: a Bedrock Data Automation project for `ocr.backend: bda` and an Amazon Textract Insights project for `ocr.backend: textract-insights`. Each has a switch, both defaulting to `true`:

| Parameter | Set to `false` when |
|---|---|
| `EnableBDAOCRProject` | the account's policy denies Bedrock Data Automation, or a VPC deployment has no `bedrock-data-automation` endpoint and no NAT route |
| `EnableTextractInsightsOCRProject` | the account's policy denies Textract Insights, or a VPC deployment cannot reach the `textract` endpoint |

At `false` the project is not created and its OCR backend is unavailable in the stack; a profile that selects it fails each page with a message saying so. Pipeline mode with Textract OCR and Blueprint mode are unaffected. A Region where a service is not offered needs neither switch: the stack detects that and deploys without the project. A project that is denied or cannot be reached fails the deployment within a few minutes, with a message naming its switch. Setting a switch to `false` on an existing stack deletes that project.

After deployment, check the Outputs tab in the CloudFormation console to find links to dashboards, buckets, workflows, and other solution resources.

## Sending Cognito's emails through Amazon SES

The web UI's Cognito user pool emails users their invitation (the temporary password),
email verification codes and password-reset codes. By default it uses Cognito's own
email, which allows only a small number of emails a day per account; once that is used
up, creating a user fails with `LimitExceededException` (the web UI's **Create User**
answers with an error) until the next day. To send them through an Amazon SES identity
you own, with SES's sending quota, set two optional stack parameters:

| Parameter | Terraform variable | Value |
|---|---|---|
| `CognitoEmailSesIdentityArn` | `cognito_email_ses_identity_arn` | The ARN of a verified SES identity in the stack's account, `arn:<partition>:ses:<region>:<account>:identity/<email address or domain>`. Empty (the default) keeps Cognito's default email. |
| `CognitoEmailFromAddress` | `cognito_email_from_address` | The From address, `idp@example.com` or `IDP Admin <idp@example.com>`, an address of that identity. Required when the identity is a domain; for an email-address identity, empty sends from that address. Setting it without `CognitoEmailSesIdentityArn` is refused. |

On Terraform, pass the identity's ARN as a value known at plan time, for example
an identity created or verified in an earlier apply: the variable decides whether
the email configuration exists, and an ARN computed in the same apply fails the plan
with `Invalid for_each argument`, as described in
[Terraform](./terraform.md).

With the identity set, the user pool's `EmailConfiguration` uses
`EmailSendingAccount: DEVELOPER` with the identity as its `SourceArn`. Clearing the
parameter on an update returns the pool to Cognito's default email. The invitation and
verification messages themselves are unchanged.

Before you set it:

1. **Verify the identity in SES**, an email address or a domain, in a Region the user
   pool may send from. Cognito allows the user pool's own Region in most Regions, and
   also `us-east-1`, `us-west-2` or `eu-west-1` in many; some Regions allow only their
   own, and Regions without SES use a named other Region. The
   [Region table in the Cognito Developer Guide](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-email.html#user-pool-email-developer-region-mapping)
   lists them.
2. **Move the account out of the SES sandbox** in that Region. In the sandbox SES
   delivers only to verified addresses, so invitations to anyone else are not
   delivered.
3. **Let the deploying principal create Cognito's email service-linked role.** Cognito
   sends with the service-linked role `AWSServiceRoleForAmazonCognitoIdpEmailService`,
   which allows only `ses:SendEmail` and `ses:SendRawEmail` and is defined by AWS. Cognito
   creates it, with the credentials of whoever creates or updates the user pool, the
   first time a pool in the account uses SES, so that principal (the CloudFormation
   service role, if the stack uses one, or the identity running `idp-cli deploy` or
   Terraform) needs `iam:CreateServiceLinkedRole` once. A grant scoped to that role is:

   ```json
   {
     "Effect": "Allow",
     "Action": "iam:CreateServiceLinkedRole",
     "Resource": "arn:<partition>:iam::<account>:role/aws-service-role/email.cognito-idp.amazonaws.com/AWSServiceRoleForAmazonCognitoIdpEmailService",
     "Condition": {"StringEquals": {"iam:AWSServiceName": "email.cognito-idp.amazonaws.com"}}
   }
   ```

   The [CloudFormation service role](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/README.md)
   in `iam-roles/` already allows service-linked roles. Once the role exists, later
   deployments need nothing more.

A headless template (`idp-cli --headless`) has no user pool, and the transform removes
both parameters. A GovCloud template (`--govcloud`) keeps the user pool, and both
parameters work there.

The stack itself grants no SES permission, and needs no sending authorization policy on
the identity: those policies are for Cognito's default email with a custom From address,
which this option does not use. If the identity already has a sending authorization
policy that denies access, Cognito's sends are refused by it.

What is checked, and when:

- The parameters' patterns are checked when the stack is created or updated.
- A From address without an identity is refused when the stack is created, and by any
  update that changes something else too. An update that changes only that parameter
  changes no resource, so CloudFormation answers `No updates are to be performed`
  instead.
- Cognito checks the identity when it applies the user pool change: an ARN naming no
  SES identity in the account fails the `UserPool` resource with
  `Invalid FROM email address ARN`, and the update rolls back.
- Nothing at deploy time checks that a domain identity has a From address: the
  stack's rules cannot tell a domain identity from an email-address one. Set
  `CognitoEmailFromAddress` whenever the identity is a domain.
- Nothing checks whether the account is out of the sandbox. In the sandbox the update
  succeeds, and emails to addresses SES has not verified are not delivered.

## Container-Based Lambda Deployment

Every Lambda function of the solution is a container image for arm64, except the one that delivers the images, `ImageBootstrapFunction`, which is inline code. `idp-cli publish` builds every image; the stack deployment builds nothing.

### Prerequisites

- `idp-cli publish` requires Docker with buildx on the publishing machine (see [Dependencies](#dependencies)), which builds the Lambda container images; two optional images may be built in an AWS CodeBuild build in the publishing account instead (see [Images whose build runs arm64 code](#images-whose-build-runs-arm64-code-the-remote-arm64-builder)).

### What the publish uploads for the images

The publish exports every image into one OCI image layout. Its blobs are content-addressed, so a layer shared by many images (the AWS Lambda base image, the `idp_common` library) is stored once. It uploads the layout to the artifacts bucket under the release's versioned prefix:

```
<prefix>/<version>/images/blobs/sha256/<hex>   every image manifest, config and layer
<prefix>/<version>/images/manifests/sha256-<hex>.json   the image list, named by the SHA-256 of its bytes
<prefix>/<version>/images/images.json          the same list: one record per image (key, digest, size, layers, templates that use it)
```

Every blob not already there is uploaded, largest first, then the image list under its content-addressed name, then `images.json`, so a stack never reads a list whose blobs are missing. A blob whose key already exists with the same size is skipped without being read, and each list is rewritten only when its bytes change, so publishing the same checkout again uploads no image data. Each image's manifest digest is then written into the templates: a function's `ImageUri` is `${ImageRepositoryUri}@sha256:<digest>`, and each `ImageBootstrap` names the content-addressed list (`ManifestKey`) and its SHA-256. A publish fails before uploading a template that still holds an unresolved publish token (`<IMAGE_DIGEST:...>`, `<..._TOKEN>`), and fails if an image it built is named by no template it uploaded.

A publish for another Region reuses every image from the local build cache, because no cache key depends on the Region or bucket, and uploads the same bytes; every Region's templates therefore pin the same digests. Nothing is deleted from the layout prefix: a blob that a later publish of the same version no longer uses stays there. Re-publishing a version with different images replaces its `images.json` but not the content-addressed list an earlier template names, so a stack still deploying from the earlier template of that version, and the garbage collection of its next update, read the list they were published with. A stack deployed from a publish made before the list was content-addressed names `images.json` itself; for that stack, a re-publish of its version while it deploys still fails `ImageBootstrap` with a SHA-256 mismatch, and the first update after it deletes no old images.

The bundled extensions' images are in the same layout, keyed `<extension directory>/<key>`, and each extension template names its own by digest. An extension stack has its own image repository and its own `ImageBootstrap`, the same code as the main stack's in copy mode, which copies only the images of that extension's template from the release's layout before any of its functions is created; the extension template names the release's image list and the artifacts bucket, which the publish writes into it. Installing, updating and uninstalling an extension therefore needs nothing from the main stack's repository. A publish that leaves an extension's images out (`IDP_SKIP_DOCKERFILE_IMAGES=1`) leaves that extension out of the catalog; the host answers a launch or update link for it with "not in this deployment's extension catalog".

### Third-party notices

The third-party software a release redistributes is attributed in files named
`THIRD-PARTY-LICENSES.txt`, in the attribution format Live Meeting Assistant uses (a
header line, entries separated by a line of 16 dashes, each entry opening with
`** <name>; version <version> -- <address>`). Each is generated from the artifacts
themselves:

```
/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt    in every published image: the third-party software in that image
THIRD-PARTY-LICENSES.txt                       beside index.html in the web UI bundle: every npm package compiled into it
<prefix>/<version>/THIRD-PARTY-LICENSES.txt    beside the images: every image and the web UI together
<prefix>/<version>/third-party-inventory.json  the same inventory, machine-readable
```

The web UI's file is written by its build (`src/ui/scripts/third-party-notices.mjs`,
a Vite plugin), from the modules of the bundle's own chunks and the packages copied
into the build whole (Monaco), and the publish refuses a UI build that has none. The
build stops on a bundled package that declares no licence, whose licence is AGPL, or
whose choice of licences the plugin's `ELECTIONS` does not settle, and on a bundled
package missing from the file.

The images are read as data, layer by layer, after the publish builds them: Python
distributions from their metadata, operating system packages from the rpm and dpkg
databases, Java libraries from the jars (a library shaded into a jar without its own
Maven metadata is identified by matching its classes against the Maven repository the
build used), and binaries and runtimes from the files that identify them. The
libraries AWS's Python runtime copies into `/var/lang/lib` are named by the package
note Amazon Linux stamps into each, and take their licence files from
`/usr/share/doc/idp/<package>/`, where the image build adds the ones the base image
lacks. A library a wheel bundles takes its licence from the section of the wheel's
licence file that names it, except a GCC runtime library under the GCC Runtime Library
Exception (libgfortran, libgomp, libgcc_s, libstdc++ and the like, recognised by file
name). Whatever the wheel's files say, that library is GPL-3.0-or-later WITH
GCC-exception-3.1, with GCC's own licence and exception texts from the registry below.
Each file in a wheel's `licenses/` subdirectories (what
pypdfium2's `libpdfium.so` is built from, for example) is a component of its own. A Go
program is listed with the modules its build information names. Every other library or
executable no package, wheel, runtime or release archive accounts for is listed by
path, as is every data file (documents, images, fonts, datasets, model files) outside a
package, with the terms a licence file beside it states. Each image then gets its file
as one more layer, so every image digest includes its notice, and a re-publish with
nothing changed produces the same digests. A public publish (`public`) makes the
release files anonymously readable with the rest of the release prefix and checks that
they are.

Operating system packages are checked image by image: every package must carry a
vendor signature in its header (rpm; its presence and key ID are read, the signature
is not verified cryptographically) or come from an apt configuration that accepts
only the Debian archive, no file may differ from its package or have been removed by a later layer, the licence and
copyright files must be present, and the package manager must be in the image. As the package managers' own verification does, the check leaves out configuration files (and, for rpm, ghost files and files whose verify flags omit the digest); it does not compare files under `/var/task`, `/var/lang`, `/var/runtime`, `/opt`, `/usr/local` and `/tmp`, which hold the image's own code and language runtimes, nor, for Debian, files under the documentation, manual, info, locale, groff, lintian and linda directories of `/usr/share` that a slim Debian image tells dpkg not to unpack. Every digest algorithm rpm records is compared; an image whose database uses one the check cannot compare, or none of whose files could be compared, fails. Each image's entry says how many files were compared. The
packages of an image that passes are referred to their distribution (Amazon Linux or
Debian) and its source packages in one entry; an image that fails has its packages
listed one by one, with the reason in `third-party-inventory.json`. The entry of each
component whose source a release publishes (see
[Third-party sources](#third-party-sources)) says that the release publishes its
complete source, as `/usr/share/doc/idp/SOURCES.txt` in the image describes and
`sources/SOURCES-MANIFEST.json` beside the images lists, when the image's
`SOURCES.txt` names the component; an image without one gets no such sentence. The
release's notice says the same for the web UI's components that the spec's web UI
group lists.

A component the artifact carries no licence text for (pip's vendored packages, the
Go modules and Go standard library in `aws-lambda-rie`, Maven artifacts shaded into a
jar, binaries in AWS's base images, the Lambda Web Adapter, npm packages published
without a licence file) takes the licence file of its public repository at that
version from a checked-in registry (`lib/idp_sdk/idp_sdk/_core/third_party/upstream/`,
and `src/ui/notices/upstream/` for the web UI), each file pinned by SHA-256; an
entry applies only to the exact version it names. Each bundled extension's UI
`THIRD-PARTY-LICENSES.txt` is uploaded beside its `ui-bundle.js` by the main publish
too. A component whose licence is not declared or not recognised, or that carries no
licence text, is a blocker: it is listed, and the publish prints it. In strict mode
(`IDP_THIRD_PARTY_NOTICE_STRICT=1`, and the default for a public publish; set it to
`0` to make a public publish report blockers without failing) a blocker, or anything
the scan could not read, fails the publish at that step: the image layout, the
configuration library and the artifacts `sam package` uploads for the nested and
pattern stacks are already in the bucket by then, and the release file, the web UI
bundle, the templates and the version pointer are not. An AGPL component, or a
JavaScript package manager (npm, npx, corepack, yarn or pnpm) in an image, fails every
publish, before the images are uploaded. `IDP_THIRD_PARTY_NOTICE=off` leaves the
image and release files out of a publish (`python3 publish.py` also takes
`--third-party-notice off`; `idp-cli publish` reads the variable); the forbidden-content
check runs even then. `idp-feature-cli publish` does the same for an extension
([The extension's third-party notice](feature-platform-developer-guide.md#the-extensions-third-party-notice)).

Layer scans are cached under `.aws-sam/images/work/cache/third-party/` by layer
digest, so a re-publish reads only new layers, and each release file is uploaded only
when its bytes change. [THIRD-PARTY-NOTICES.md](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/THIRD-PARTY-NOTICES.md)
says where each file is and how to regenerate the release file locally.

### Third-party sources

Each release publishes, beside its images, the complete source of every third-party component in its artifacts that no distribution's package manager installed and that falls in one of two classes:

- **a language runtime no package manager installed**, whatever its licence: CPython in `/var/lang` of the AWS Lambda Python base image and in `/usr/local` of the Test Set Generator's Debian image, and Amazon Corretto, the Java runtime of the workflow decision engine;
- **any other component whose declared licence names a family that asks for source** (GPL, LGPL, MPL, EPL, CDDL, EUPL, AGPL), counted before any licence election, so a dual licence such as `MPL-2.0 OR Apache-2.0` is in the class. This covers PyPI, npm and Maven packages installed unmodified, libraries a wheel bundles, and the libraries AWS's Python runtime copies into `/var/lang/lib`.

Components that Amazon Linux's or Debian's package manager installed are outside both classes: their source is the distribution's own source package for the installed version (`rpm -qa` or `dpkg -l` in an image lists them, and the build leaves the package databases and package managers as the base image has them).

The set is not a fixed list. The publish's third-party inventory (`idp_sdk/_core/third_party`, which also writes the notices) reads every image and the web UI bundle's module graph and records each component's declared licence; the sources step takes every component in those classes from it and requires a source for each one. The components are of four kinds: the runtimes; the Amazon Linux libraries in `/var/lang/lib` (readline, gdbm, libxcrypt); PyPI, npm and Maven packages under a weak-copyleft or dual licence (certifi, pip's vendored copy included, pathspec and tqdm in the Lambda images; javaparser-core, Saxon-HE and ECJ, shaded unmodified into the DMN engine's jar; dompurify and jszip in the web UI; and certifi, svglib and pyphen in the generator image); and the libraries a wheel bundles, of which the generator image's opencv-python wheel carries FFmpeg and Qt. opencv-python itself is in neither class (it is under Apache-2.0 and MIT), and its source is published beside FFmpeg's and Qt's because it holds the build that produced those libraries. `python -m idp_sdk._core.sources scan` prints, for each image, what it holds.

A component in those classes that is an exact upstream release needs no entry anywhere: the publish derives its source from the image's contents and checks it against what that upstream publishes. A Python distribution gets its PyPI source distribution at the installed version, at the SHA-256 PyPI lists; an npm package its registry tarball, at the registry's `sha512` integrity; a Maven artifact its Maven Central `-sources.jar`, at the checksum Maven Central serves beside it; and CPython the python.org source archive of the detected version, with its detached signature checked against the release manager's key for that version line, as python.org's list of release signing keys gives it (3.12 and 3.13 today; python.org signs 3.14 and later with Sigstore only, so those versions need a pinned entry). This holds for an image on any base image, including one the host's spec has no group for: an extension built on its own base needs no `third-party-sources.json`, and its publish fetches, checks and publishes those sources as the release's does. A derived source is listed in `SOURCES-MANIFEST.json` with its file, SHA-256 and upstream address; it is not in an image's `SOURCES.txt`, which the image build writes before the image exists. A component no rule derives (a library a wheel bundles, a binary, a file a distribution built outside its package manager) needs a pinned entry, and the publish fails, naming it, until it has one.

The checked-in spec `third-party-sources.json` at the repository root pins the rest, and the sources this repository's own images name in their `SOURCES.txt`, each at its exact version: the file the release publishes, its SHA-256, the upstream address it comes from, and which inventory components it covers (`covers`). Each source is the upstream's own release file: the PyPI source distribution, the npm package tarball, the Maven Central sources jar, the python.org, ffmpeg.org or download.qt.io release archive, GitHub's archive of the Corretto tag, or the Amazon Linux 2023 source RPM. One component the classes name is listed instead, by exact name and group with its reason, in `images/third-party-sources-allowlist.json` (a registered gate exemption, where an entry no image of a whole release holds fails as stale): the GCC OpenMP runtime in the scikit-learn wheel, under the GCC Runtime Library Exception. A licence named from a licence file leaves out the sections that license only Autoconf build scripts, so ICU in the pypdfium2 wheel, whose file names the GPL only for `config.guess` and `config.sub`, is Unicode-3.0 OR ICU and needs no source. bzip2, xz and SQLite in `/var/lang/lib` are listed there too, because their licences ask for no source.

The spec groups the images by the base image they are built `FROM`: the Lambda Python and Lambda Java bases of `images/base-images.lock.json`, the Debian `python:3.12-slim-bookworm` digest that the Test Set Generator's `image.json` pins inline, and a group for the web UI bundle. The image build adds one layer to every image of a group, at the end of the image:

```
/usr/share/doc/idp/SOURCES.txt                  each component of the image's group, its licence, and its file and SHA-256 under sources/
/usr/share/doc/idp/gdbm/COPYING                 the Python images: copied unmodified from the gdbm source RPM
/usr/share/doc/idp/libxcrypt/AUTHORS            the Python images: copied unmodified from the libxcrypt source RPM
/usr/share/doc/idp/libxcrypt/COPYING.LIB
/usr/share/doc/idp/libxcrypt/LICENSING
/usr/share/doc/idp/pyphen/COPYING.GPL           the generator image: copied unmodified from the pyphen source distribution
/usr/share/doc/idp/pyphen/COPYING.LGPL
/usr/share/doc/idp/pyphen/COPYING.MPL
```

The other licence texts are already in the images (readline's in `/usr/share/licenses/readline/`, Corretto's in `/var/lang/legal/java.base/`, each wheel's in its `.dist-info` directory, and FFmpeg's and Qt's in the opencv-python wheel's `cv2/LICENSE-3RD-PARTY.txt`), and the check requires each one at the SHA-256 the spec pins. The licence copies are kept in `images/notices/` and checked against the spec, so an edited copy fails the build. Each image's own notice, `/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt`, says for each component in the classes that its complete source is published, when the image's `SOURCES.txt` names it, and the release's notice says the same for the web UI's components.

Every publish then checks the images it built and publishes their sources, together with the web UI group's, before it uploads any image:

```
<prefix>/<version>/sources/<name>-<version>.<ext>                         the release's: the Lambda images' and the web UI's
<prefix>/<version>/sources/SOURCES-MANIFEST.json                          each file with its version, licence, images, SHA-256 and origin
<prefix>/extensions/<id>/<extension version>/sources/<name>-<version>.<ext>   an extension's: what its own group's images hold
<prefix>/extensions/<id>/<extension version>/sources/SOURCES-MANIFEST.json
```

A group can belong to one extension (`extension` in the spec): the Test Set Generator's image is the only one today. Its `SOURCES.txt` points at the extension's own `sources/`, under the extension's version, and the publish puts that image's sources there and not in the release's. `idp-cli publish` writes the release's `sources/` and the generator's; `idp-feature-cli publish` writes one extension's `sources/`, holding everything its images hold. CPython and certifi are in both, because both kinds of image hold them.

The web UI's components are checked before any of this is uploaded, from the production packages of `src/ui/package-lock.json`, which list at least what the bundle holds; the publish checks them again against the bundle's own module graph when it generates the notices. The check reads every layer of every image as data, including files a later layer deletes, and the publish fails, naming the image and the component, when:

- an image or the web UI bundle holds a component in the two classes that no source of the spec covers for its group and no rule above derives (a library a wheel bundles, a binary), or whose derived source does not match what its upstream publishes;
- an image holds a component a detector of the spec finds at a version the spec does not list. Detectors read the runtimes' and libraries' own version strings: the JDK's from `/var/lang/release` and `libjvm.so`, so a Java base whose JDK does not match the Corretto archive is refused, and FFmpeg's from the bundled `libavutil` (a library whose version string cannot be read fails too) and from each bundled library's file name;
- an image of an extension's group is not one of that extension's images in the publish;
- an image that holds a component lacks one of its licence files, or holds one with other bytes than the spec pins;
- an image lacks its `SOURCES.txt`, or holds one the spec no longer renders;
- the spec lists a component that no image of its group (or the web UI) holds.

Each source is downloaded once, from the address the spec pins, checked against its SHA-256 (and an archive with an `archiveCheck` must hold the given member: Corretto's `version.txt`, CPython's `patchlevel.h`, FFmpeg's `RELEASE`), and cached by SHA-256 under `.aws-sam/sources/`, so publishing the same release again or to another Region downloads nothing. Throttling and server errors are retried with backoff. A file is uploaded only when its key is empty: a key that already holds the same SHA-256 is left alone, and one that holds other bytes is never replaced, so the publish stops and names it. The files have the same visibility as the images.

An image of a generated recipe (`python`, `python-lwa`, `java`) built from an overridden base image (`--lambda-python-base-image` and the like) is checked against the group of the base its recipe always uses, so a substitute base that holds other versions of these components fails the check until the spec lists them. A `dockerfile`-recipe image on an overridden base belongs to no group, so the check refuses the components it inherits; publish such a build with `--no-third-party-sources`. `SOURCES-MANIFEST.json` is rewritten when a re-publish of the same version follows a spec edit, while the source files are never replaced. `--no-third-party-sources` (`--third-party-sources off` for `publish.py`) turns the check and the upload off, for a developer publish; the image layer is added either way, so the images are the same. The step needs HTTPS access to every address the spec pins (`cdn.amazonlinux.com`, `github.com`, `files.pythonhosted.org`, `registry.npmjs.org`, `repo1.maven.org`, `www.python.org`, `ffmpeg.org` and `download.qt.io`).

A release published before this step existed gets its sources with `idp-cli backfill-compliance --version <version> --region <region>`. The command reads the release as a customer does, anonymously: the main template, the image list it names, and every image blob, each checked against its digest. It checks the images against `third-party-sources.json` as a publish does, with their third-party inventory, except for the notice files, which the release's images predate (a component the spec does not cover at the version found still stops it), and plans the upload of the sources the images hold under `<prefix>/<version>/sources/` and under each open-source extension's `<artifactPrefix>/<latestVersion>/sources/`, where `latestVersion` is the extension's own version in the release's catalog. The release's own `sources/` gets what its images outside an extension's group hold and the web UI group's packages, once the production packages of the tag's UI lockfile are checked against that group; each extension's gets what its own images hold. A group's completeness and `notShipped` entries are checked over the whole release, not over one extension's images. `image_work_dir` (the SDK's `backfill_compliance`; by default the checkout's `.aws-sam/images/work` when it exists) is an image engine work directory whose Maven repository identifies the classes shaded into a released jar, for both the sources and the notice; without one those classes are not found. With `--upload` it writes only keys that do not exist yet, with the release's `public-read` ACL. It refuses to replace a key that holds other bytes, and never writes the images, templates or catalog. The images are checked against the `third-party-sources.json` of the checkout it runs from, so it refuses, naming the base image, when the release's `images/base-images.lock.json` (read from the release's tag) pins a different base image digest than that checkout does. Run it from a checkout that has `third-party-sources.json` (this release or later) and pins the same base images as the release. A release whose base images no such checkout pins cannot be backfilled with this command. An open-source extension in the catalog whose images the release does not hold under its directory name is reported as a failure rather than as needing nothing. The release bucket and prefix are read from `CHANGELOG.md`'s template URLs for that release and Region unless `--bucket` and `--prefix` are given, and `--seed-layout` points at a local layout whose blobs are used when they hash to the release's digests. Beside each target's `sources/` it also plans, and with `--upload` writes, the release's third-party notice, `THIRD-PARTY-LICENSES.txt` and `third-party-inventory.json`, generated from the same images (only new keys, `public-read`); the plan lists both keys for every target. The notice is generated before anything is written, and while it has anything a strict `--public` publish refuses (a blocker, an item it could not read, or what no release may ship) the run writes nothing; the dry run lists each one, and a package whose tarball cannot be read is listed as unresolved while the rest of the notice is still generated. For the web UI it lists every production package of the tag's lockfile, with each licence file read from the npm tarball the lockfile pins (checked against its integrity hash), so a backfill also needs HTTPS access to the addresses the lockfile resolves to (the npm registry, for a public lockfile).

To add or update a source (after a base image digest or a dependency changes, when the publish names a component no source covers), copy an entry in the spec, set the new version, file names, address and `covers`, with a SHA-256 of 64 zeros and a size of 0, and run `python -m idp_sdk._core.sources pin`. It downloads the file, checks it against what its upstream publishes (`verify`: the SHA-256 PyPI lists for a source distribution, the integrity the npm registry lists for a tarball, the checksum file Maven Central or download.qt.io serves beside the file, or a detached OpenPGP signature by the key with the pinned fingerprint, which needs `gpg`), and only then writes its SHA-256 and size. For a source RPM, take the address `dnf download --source --url <name>-<version>` prints in an Amazon Linux 2023 container of the base image's release, and check the file with `rpm -K` before committing. Then check the new images as a publish does:

```bash
python -m idp_sdk._core.sources check                    # the spec and the licence copies, offline
python -m idp_sdk._core.sources verify                   # every pinned download against its upstream again
python -m idp_sdk._core.sources scan .aws-sam/images/oci --work-dir .aws-sam/images/work
                                                         # every image of a local layout, as a publish does
python -m idp_sdk._core.sources scan .aws-sam/images/oci --work-dir .aws-sam/images/work --stage DIR
                                                         # also write DIR/sources/ as the publish would upload it
python -m idp_sdk._core.sources collect /path/to/dir     # fetch and check every source
```

### How the stack gets its images

At deployment, `ImageBootstrap` (a custom resource, the first thing the stack creates after its preflight check) copies the images of the root stack and its nested stacks from the artifacts bucket into the stack's own ECR repository, `ImageRepository`, byte for byte through ECR's layer-upload API, skipping blobs the repository already has. Every function then pulls its image from that repository by digest, so CloudFormation and Lambda refuse any image that is not the released one. On a stack update it copies only what changed and deletes images that belong to neither the new release nor the previous one, so a rollback still finds its images. The copier needs read access to `<prefix>/*/images/*` of the artifacts bucket, which the template grants its role.

### Pushing the images to a repository you own (`--ecr-repository`)

`idp-cli publish --ecr-repository <account>.dkr.ecr.<region>.amazonaws.com/<name>` pushes every image the publish built straight into an ECR repository you own, in the publish Region, instead of uploading the layout to S3. The push runs before any template is uploaded and uses the same byte-preserving copy, so the digests in the templates are the digests in your repository, and a second push of the same build uploads nothing. Only `images.json` and the image manifests (a few kilobytes each) go to the artifacts bucket, because that is all a stack needs to check the images. Deploy a stack from such a publish with `idp-cli deploy --ecr-repository <the same URI>` (the `ExternalImageRepositoryUri` parameter): the stack then creates no repository of its own, and its `ImageBootstrap` checks that every image of the release is in yours and fails, naming the missing ones, if any is not. A stack deployed from that publish without the parameter has no image blobs to copy and fails at `ImageBootstrap`. Do not use the previous release's pattern-stack repository (`<stack>-patternstack-...-ecrrepository-...`) as your repository: an upgrade deletes it with everything in it, so the upgrade's preflight refuses it. The permissions the push needs and the repository policy the stack needs are in [IDP CLI](./idp-cli.md#publish).

### Monitoring Container Deployments

```bash
# The stack's image repository (when it has its own)
REPO=$(aws cloudformation describe-stack-resource --stack-name <stack-name> \
  --logical-resource-id ImageRepository \
  --query StackResourceDetail.PhysicalResourceId --output text)

# View the images and their digests
aws ecr describe-images --repository-name "$REPO" \
  --query 'imageDetails[].[imageDigest,imageTags[0]]' --output text

# The digest a function runs, which is the one its template pins
aws lambda get-function --function-name <function-name> \
  --query '[Code.ImageUri,Code.ResolvedImageUri]'

# View container logs
aws logs tail /aws/lambda/<function-name> --follow
```

## Updating an Existing Stack

To update an existing GenAIIDP deployment to a new version:

1. Log into the [AWS console](https://console.aws.amazon.com/)
2. Navigate to CloudFormation in the AWS Management Console
3. Select your existing GenAIIDP stack
4. Click on the "Update" button
5. Select "Replace current template"
6. Provide the new template URL:
   - us-west-2: `https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/idp-main.yaml`
   - us-east-1: `https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/idp-main.yaml`
   - eu-central-1: `https://s3.eu-central-1.amazonaws.com/aws-ml-blog-eu-central-1/artifacts/genai-idp/idp-main.yaml`
   - ca-central-1: `https://s3.ca-central-1.amazonaws.com/aws-bigdata-blog-replica-ca-central-1/artifacts/genai-idp/idp-main.yaml`
7. Click "Next"
8. Review the parameters and make any necessary changes
   - The update will preserve your existing parameter values
   - Consider checking for new parameters that may be available in the updated template
9. Click "Next", then "Next" again on the Configure stack options page
10. Review the changes that will be made to your stack
11. Check the acknowledgment box for IAM capabilities
12. Click "Update stack"
13. Monitor the update process in the CloudFormation console

> **Note**: `CustomerManagedKmsKeyArn` cannot be changed by an update. A stack
> created with its own key keeps it, and a stack created with a supplied key keeps
> that one; an update that sets, clears or changes the parameter is refused and
> rolled back. See [Customer Managed KMS Key](./customer-managed-kms-key.md).

> **Note**: Updating the stack may cause some resources to be replaced, which could lead to brief service interruptions. Consider updating during a maintenance window if the solution is being used in production.

### Upgrading from a release whose functions were zip files

Releases up to 0.6 packaged their Lambda functions as zip files; this release packages
every function as a container image. An upgrade from 0.6.14 or any later release is still
one ordinary stack update, from the console as above or with `idp-cli deploy` on the
existing stack, and it keeps your configuration versions, documents, tracking records,
test sets, knowledge base and issued MCP credentials. From 0.5.16 through 0.6.13 it takes
two updates, first to 0.6.16 and then to this release, because the tracking table lacks
two indexes this release declares and DynamoDB adds only one per update; see
[From v0.6.13 or earlier: two updates](./migration-v0618-to-v070.md#from-v0613-or-earlier-two-updates).

Replacing a function gives it a new ARN, and CloudFormation cannot change the function
behind an existing custom resource, so the release gives each custom resource a new
logical id or removes it. CloudFormation then sends the old custom resource a Delete
during the update's cleanup, and that Delete runs the **previous release's** code, which
for many of them would delete what the renamed resource has just taken over. The
template's `UpgradeNeutraliser` resource prevents that: it runs after every other
resource has been updated and before any cleanup, and attaches a small shim to each
previous-release function behind a custom resource, so that those Deletes are answered
without acting. The few old Deletes that are no-ops or that cleanup needs (one empties the
old image repository) still run, and the neutraliser itself empties the old workflows
engine bucket so that cleanup can delete it. If the update fails and rolls
back, the rollback removes the shim again, leaving every function's handler, layers and
code exactly as they were.

Check an upgrade before you run it:

```bash
idp-cli upgrade check --stack-name <your-stack> --template-url <the new template URL>
```

It reports the deployed and target releases, the previous-release functions the update
will shim, and every reason the update would be refused: a stack that is not in a state
an update can start from, a release older than 0.5.16, a table that would gain or lose
more than one index in the update, another stack importing an export this release
changes, a function that still carries the shim from an earlier failed
rollback, or a function that cannot carry it (five layers, or a code signing
configuration that enforces signatures). `idp-cli deploy` runs the same check before it
updates an existing stack and submits nothing when the check refuses.

#### A stack with extensions installed: update the extensions first

An extension of 0.6.18 or earlier imports three exports of the main stack
(`<StackName>-RegisterFeatureFunctionArn`, `-RegisterFeatureHooksFunctionArn` and
`-ApplyFeatureConfigPresetFunctionArn`) whose value this release changes, and
CloudFormation cannot change an export while another stack imports it. The extensions
of this release import none of them, and they install, update and uninstall on a 0.6.18
main stack as well as on one of this release. So upgrade in this order:

1. Update each installed extension to this release: from its page in the web UI
   (**Update**), or by updating its stack (`<StackName>-feature-<id>`) with the
   extension's template from this release. The extension's own `UpgradeNeutraliser`
   stops its previous release's uninstall from running during that update, so the
   extension stays registered and its configuration preset is kept (the update does
   re-save the preset, and records a new install time and installer).
2. Update the main stack.

If the main stack is updated first, its update is refused at its first step
(`ImageBootstrapPreflight`), within a few minutes, naming each extension stack that
still imports a changing export, and rolls back with nothing changed. `idp-cli upgrade
check` reports the same before you start. A stack that imports one of those exports and
has no version in this release (an extension you wrote yourself, or another stack of
yours) must be changed by you before the main stack's update. Replace each such
`Fn::ImportValue` with the ARN the export takes after the upgrade, which is built from
the function's new fixed name:
`arn:<partition>:lambda:<region>:<account>:function:<StackName>-fp-register-feature`,
`-fp-register-feature-hooks` or `-fp-apply-feature-config-preset`. Do not hardcode the
value `aws cloudformation list-exports` shows today: it names the previous release's
function, which the upgrade deletes. The fixed-name function exists only once the main
stack's update has created it, so the importer cannot call it in between. A stack
importing `<StackName>-DmnEngineFunctionArn` must remove the import and read the export
again after the upgrade: the DMN engine function is replaced, and with it the alias the
export names. The preflight refuses the update while any stack imports it, as it does
for the other three.

An extension of this release imports the host exports a 0.6.18 main stack has. The Test
Set Generator imports `<StackName>-ConfigurationBucketName`, which main stacks before
0.6.14 do not export, so on a main stack older than 0.6.14 with that extension installed,
upgrade the main stack to 0.6.18 first (its extension then updates as above), or uninstall
the extension before the upgrade and install it again afterwards.

If the main stack's update fails and rolls back after the extensions were updated, the
extensions keep working against the previous main stack.

> **Note**: Upgrade with the published template, never with a template downloaded from
> the deployed stack. CloudFormation's `GetTemplate` returns every non-ASCII character
> as `?`, so resubmitting it rewrites stored values that contained one.

If a rollback cannot remove the shim from every function, the neutraliser sends an alert
to the stack's alerts topic (the `AdminEmail` address receives it once the subscription is
confirmed) naming each function, and `idp-cli upgrade check` and `idp-cli deploy` refuse
until it is removed. CloudFormation itself shows nothing: the stack still reaches
`UPDATE_ROLLBACK_COMPLETE`. Remove it before anything else:

```bash
idp-cli upgrade restore-shims --stack-name <your-stack>
```

> **Note**: When you upgrade to a release that includes the alerts subscription,
> the update subscribes the address already in your `AdminEmail` parameter to the
> CloudWatch alerts topic, so an *"AWS Notification - Subscription Confirmation"*
> email arrives at that address. The update succeeds either way, but **alarm
> notifications are not delivered until someone clicks that confirmation link**.
> See [Who receives the alerts](./monitoring.md#who-receives-the-alerts) for how
> to check the subscription status and how to notify a team or a pager instead of
> one mailbox.

## Testing the Solution

### Method 1: CLI-Based Batch Testing (Recommended for Automation)

For batch processing, evaluation workflows, or automated testing:

#### Quick Batch Test

```bash
# Install the CLI, from the repository root. All three first-party packages go in
# ONE pip invocation, so the sibling names they require resolve from this checkout.
# `make setup` does the same thing. See docs/dependency-confusion.md.
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_cli_pkg

# Process sample documents
idp-cli run-inference \
    --stack-name IDP \
    --dir ./samples/ \
    --batch-id sample-test \
    --monitor
```

**What you'll see:**
```
✓ Uploaded 3 documents to InputBucket
✓ Sent 3 messages to processing queue

Monitoring Batch: sample-test
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
 Status Summary
 ─────────────────────────────────────
 ✓ Completed      3     100%
 ⏸ Queued         0       0%
```

#### Download Results

```bash
# Download all results
idp-cli download-results \
    --stack-name IDP \
    --batch-id sample-test \
    --output-dir ./test-results/

# View extraction data
cat ./test-results/sample-test/lending_package.pdf/sections/1/result.json | jq .
```

#### Evaluation Workflow Testing

Test accuracy with validated baselines:

```bash
# 1. Process documents initially
idp-cli run-inference \
    --stack-name IDP \
    --dir ./test-docs/ \
    --batch-id baseline-run \
    --monitor

# 2. Download and validate results
idp-cli download-results \
    --stack-name IDP \
    --batch-id baseline-run \
    --output-dir ./baselines/ \
    --file-types sections

# 3. Manually review and correct baselines
# (Edit ./baselines/baseline-run/*/sections/*/result.json as needed)

# 4. Create manifest with baselines
cat > eval-manifest.csv << EOF
document_path,baseline_source
./test-docs/invoice.pdf,./baselines/baseline-run/invoice.pdf/
./test-docs/w2.pdf,./baselines/baseline-run/w2.pdf/
EOF

# 5. Reprocess with evaluation
idp-cli run-inference \
    --stack-name IDP \
    --manifest eval-manifest.csv \
    --batch-id eval-test \
    --monitor

# 6. Download evaluation results
idp-cli download-results \
    --stack-name IDP \
    --batch-id eval-test \
    --output-dir ./eval-results/ \
    --file-types evaluation

# 7. Review accuracy metrics
cat ./eval-results/eval-test/invoice.pdf/evaluation/report.md
```

**For complete evaluation workflow documentation**, see [IDP CLI - Complete Evaluation Workflow](./idp-cli.md#complete-evaluation-workflow).

---


### Method 2: Direct S3 Upload Testing (Simple)

1. Open the `S3InputBucketConsoleURL` and `S3OutputBucketConsoleURL` from the stack Outputs tab
2. Open the `StateMachineConsoleURL` from the stack Outputs tab
3. Upload a PDF form to the Input bucket (sample files are in the `./samples` folder):
   - Recommended: [samples/lending_package.pdf](../samples/lending_package.pdf)
4. Monitor the Step Functions execution to observe the workflow
5. When complete, check the Output bucket for the structured JSON file with extracted fields

#### Upload Multiple Files for Volume Testing

To copy a sample file multiple times:

```bash
n=10
for i in `seq 1 $n`; do 
  aws s3 cp ./samples/lending_package.pdf \
    s3://idp-inputbucket-kmsxxxxxxxxx/lending_package-$i.pdf
done
```

---

### Method 3: Web UI Testing (Interactive)

1. Open the Web UI URL from the CloudFormation stack's Outputs tab
2. Log in using your credentials (the temporary password from the email if this is your first login)
3. If the **Welcome** page opens, choose **Enter IDP Console**
4. Open **Upload Documents** from the **Documents** section of the side navigation. Uploading is open to the Admin and Author groups; the user the stack creates for `AdminEmail` is an Admin, and a Viewer, Reviewer or Annotator has no Upload Documents page (see [Upload Documents](web-ui.md#upload-documents))
5. Under **Document source**, choose **From my computer** and select a file of one of the [accepted file types](web-ui.md#accepted-file-types), such as [samples/lending_package.pdf](../samples/lending_package.pdf), or choose **Sample documents** and select a bundled sample
6. Choose **Upload** (**Process sample** for a bundled sample), then follow the document's processing in the **Document List**
7. View the extraction results once processing is complete
