---
title: "Terraform Deployment (Experimental)"
description: "Experimental: deploy the generated Terraform module with Terraform or OpenTofu, or with `idp-cli deploy --terraform`"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Terraform Deployment (Experimental)

The accelerator can be deployed with Terraform or OpenTofu as well as with
CloudFormation. This page explains where the Terraform module comes from, how to
deploy, change, upgrade and delete it, and how a Terraform deployment differs from a
CloudFormation one. Terraform support is experimental: the module has been deployed
end to end and has passed the integration suite, but it has had far less use than the
CloudFormation templates, and some features are not yet available for it. Those are
listed under [Differences from CloudFormation and current limitations](#differences-from-cloudformation-and-current-limitations).

If you deploy the accelerator today with the separate `awslabs/genai-idp-terraform`
repository, read [Migrating from genai-idp-terraform](./terraform-migration.md) as
well. That repository is a different implementation, so its state cannot simply be
moved onto this module; a new deployment of the module adopts its buckets, tables,
KMS key and user pool instead, with `idp-cli terraform migrate-from-genai-idp-terraform`.

Demo video (about 3.5 minutes): deploying from the published module and from a local
clone, updating, and planning a migration from `genai-idp-terraform`, all with
`idp-cli`.

https://github.com/user-attachments/assets/e207110a-3301-4242-9f41-4edc8dd7ade9

## What it is

The Terraform module is generated from the accelerator's CloudFormation templates,
the same templates the [Deployment Guide](./deployment.md) deploys. A translator in
this repository reads the published main template and its nested templates and writes
a Terraform module tree: a root module, plus one child module for each nested stack.
A release publish (`publish.py`) generates it from the templates it has just
published and uploads it beside them, unless run with `--no-terraform`, so a module
and the CloudFormation templates of the same version deploy the same resources with
the same settings. `idp-cli publish` does the same when given `--terraform`.

The generated module uses these providers:

- `hashicorp/aws`, version 6, for every resource;
- `hashicorp/time`, for the short waits that let IAM changes propagate before they are
  used, and for the wait a destroy makes before it deletes the roles of functions in a
  VPC (see [Deleting a deployment whose functions are in a VPC](#deleting-a-deployment-whose-functions-are-in-a-vpc));
- `hashicorp/random`, version 3, which generates the value of the MCP caller signing
  secret when that secret is created (see
  [Secret values in plan and apply output](#secret-values-in-plan-and-apply-output)).

The module does not use `hashicorp/awscc` or the AWS Cloud Control API. Releases of
the module before this change created some of their resource types through `awscc`; an upgrade from one of them adopts those resources without recreating them
(see [Upgrading from a module that used awscc](#upgrading-from-a-module-that-used-awscc)).

The exact version constraints are in the module's `versions.tf`. The module requires
Terraform 1.7 or later, or OpenTofu 1.10 or later. OpenTofu before 1.10 cannot read
the `removed` blocks a release writes when it renames a custom resource (see
[What keeps an upgrade from replacing a resource](#what-keeps-an-upgrade-from-replacing-a-resource)).
The module's `required_version` still says `>= 1.7.0`, because Terraform and OpenTofu
read the same constraint and Terraform 1.7 is supported, so `idp-cli deploy
--terraform` checks the OpenTofu version itself and refuses one before 1.10 before it
runs `init`. From your own root configuration, an older OpenTofu fails at `init` with
`Blocks of type "lifecycle" are not expected here` once the module holds such a
block, and changes nothing.

CloudFormation custom resources, which run a Lambda function during a stack operation,
are reproduced by a small bridge Lambda function that the module creates. It calls each
handler the way CloudFormation would and passes the handler's answer back to Terraform.
You do not interact with it, but you will see it among the deployment's resources.

Every other function the module deploys is an `arm64` container image, pulled by
digest from an ECR repository the module creates for the deployment. The images are
built when the release is published, not when it is deployed: the module's image
bootstrap copies them from the release's published image layout into that
repository at the start of the apply. The module has no CodeBuild project and no
Lambda layer. See
[Upgrading to the release whose functions are container images](#upgrading-to-the-release-whose-functions-are-container-images)
for what an upgrade from an earlier module changes.

## Prerequisites

You need the following before you deploy:

- An AWS account and credentials with administrator-level permissions, as for a
  CloudFormation deployment (see the
  [administrator access requirements](./deployment.md#administrator-access-requirements)).
  A new deployment needs CloudFormation permissions for one thing only: the
  [read-only label stack](#the-read-only-label-stack), which holds no resources and
  needs `cloudformation:CreateStack` and its related actions. Turn it off, and the
  deployment needs no `cloudformation:` action at all, Cloud Control's included:
  pass `--terraform-no-label` to `idp-cli deploy --terraform`, or set
  `enable_cfn_stack_label = false` on the module in your own root configuration (see
  [What still uses CloudFormation](#what-still-uses-cloudformation)). When the
  deployment uses an external OIDC identity provider, the credentials also need
  `secretsmanager:GetSecretValue` on the client secret that
  `ExternalIdPOIDCClientSecretArn` names, and `kms:Decrypt` on that secret's key if it
  is a customer managed key, because the module reads the client secret at every plan
  (see [Secret values in plan and apply output](#secret-values-in-plan-and-apply-output)). When the deployment uses a
  customer-managed KMS key, the credentials also need `kms:Decrypt` and
  `kms:GenerateDataKey` on that key: the label stack's template is stored in the
  custom-resource bridge's bucket, which is encrypted with the key, and CloudFormation
  reads it with the caller's credentials. A deploying role that is
  scoped rather than administrator-level is described under
  [Deploying with a scoped role](#deploying-with-a-scoped-role).
- Terraform 1.7 or later, or OpenTofu 1.10 or later, on your path.
- Access to the Amazon Bedrock models the solution uses, in the Region you deploy to.
  The models the shipped configuration defaults call are listed in the
  [README](../README.md), under the request-access note; the authoritative set is
  whatever `lib/idp_common_pkg/idp_common/config/system_defaults/` names, plus any
  model your own configuration names.
- Read access to the S3 bucket the module was published to. The module refers to the
  container image layout, the web UI bundle and the other artifacts that the
  CloudFormation publish uploaded beside it, exactly as the CloudFormation template
  does; the deployment's image bootstrap copies the images from that layout into the
  deployment's own ECR repository during the apply. Docker is not needed.
- For the `idp-cli` route, `idp-cli` installed from a checkout of this repository, as
  described in [IDP CLI](./idp-cli.md#installation).

### Deploying with a scoped role

A Terraform deployment has no CloudFormation service role: every call is made with
the credentials Terraform runs with, so those credentials need everything a
CloudFormation service role for the solution needs. A role modelled on the example in
[`iam-roles/cloudformation-management/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/tree/develop/iam-roles/cloudformation-management)
needs the following:

- The service-wide grants that role holds for the services the solution uses. The
  `aws` provider reads back more of each resource than CloudFormation does (every
  configuration of a bucket, for example), and a grant narrowed to the actions
  CloudFormation calls refuses those reads.
- IAM writes on the roles the module creates. Every role is named after the
  deployment, as CloudFormation names an unnamed role: `<stack>-<LogicalId>-<hash>`,
  cut to IAM's 64 characters, and `<stack>-CfnBridge-<hash>` for the
  custom-resource bridge's role. A role CloudFormation retains also ends in its
  creation time, so deploying the same stack name again after a delete does not
  collide with the role the delete kept. A grant of `iam:CreateRole`, `iam:PassRole` and the
  role-policy actions on `role/<stack prefix>*` therefore covers them, provided the
  stack name starts with that prefix.
- If the role allows creating roles only with a given permissions boundary (the
  example role's `iam:PermissionsBoundary` condition), pass that boundary as
  `PermissionsBoundaryArn`. The module applies it to every role it creates, the
  bridge's role included, the way the template's `HasPermissionsBoundary` condition
  does.

A complete deployment with such a role has not been run; the list above follows
from what the module creates, not from a measured run.

Plan where Terraform state will live before the first apply. The state holds every
setting you pass, including sensitive ones, and some of the module's outputs are
credentials (the MCP client secrets, for example). A remote backend with encryption
and locking, such as the `s3` backend, is the usual choice for a deployment you intend
to keep.

### Secret values in plan and apply output

Terraform prints every resource's and data source's `id` in plan and apply output,
and shows any attribute the provider does not mark sensitive. The module keeps the
secret values it handles out of both, so a plan or apply log, a CI job log
included, holds none of them:

- The MCP caller signing secret's value is generated by a `random_password` resource
  (`random_password.mcp_caller_signing_secret_value`), whose result the `random`
  provider marks sensitive and whose `id` is the constant `none`. The module writes
  it to Secrets Manager once, when the secret is created, and never again.
- The external OIDC identity provider's client secret is read with an
  `aws_secretsmanager_secret_version` data source, whose `secret_string` the `aws`
  provider marks sensitive and whose `id` is the secret's ARN and version stage. The
  custom resource that reads it under CloudFormation (`ResolveOIDCClientSecretG2`)
  still runs, and answers `NoEcho`, so the custom-resource bridge returns none of its
  data to Terraform.

Both values are still in the Terraform state, as every sensitive value is, so the
advice about where the state lives applies to them.

## Getting the module

Each release that includes the Terraform module publishes it as a zip archive in the
same S3 bucket and under the same prefix as that release's CloudFormation templates.
For a release version `<version>`, the files are:

| Object | Content |
|---|---|
| `<prefix>/<version>/terraform/idp-terraform-<version>.zip` | the module tree |
| `<prefix>/<version>/terraform/idp-terraform-<version>.zip.sha256` | the SHA-256 checksum of the archive |
| `<prefix>/terraform/idp-terraform-versions.json` | the [versions index](#the-versions-index): every published version, its object key, checksum and date |
| `<prefix>/terraform/idp-terraform-latest.json` | `{"version", "moduleUrl", "sha256"}` for the most recently published module |

The headless and GovCloud template variants, when a publish produces them, are
published as modules of their own beside the standard one, with the variant in each
name: `<prefix>/<version>/terraform/idp-terraform-<variant>-<version>.zip`, its
`.zip.sha256`, `<prefix>/terraform/idp-terraform-<variant>-versions.json` and
`<prefix>/terraform/idp-terraform-<variant>-latest.json`, where
`<variant>` is `headless` or `govcloud`. The headless module has no web UI, Cognito,
agents or knowledge base, and so no `admin_email` variable; the GovCloud module keeps
the UI, has no CloudFront resources, and serves the UI through API Gateway.

The module source URL is the HTTPS S3 URL of the zip, for example
`https://s3.us-west-2.amazonaws.com/<bucket>/<prefix>/<version>/terraform/idp-terraform-<version>.zip`.
Terraform accepts an HTTPS URL ending in `.zip` as a module source, downloads it at
`terraform init` and extracts it. The public release is published to the same bucket
and prefix as the Launch Stack templates of the
[Deployment Guide](./deployment.md#option-1-one-click-cloudformation-console-deployment-recommended-for-first-time-users),
so for a release `<version>` (for example `0.6.15`) the module source in each Region
is:

| Region | Module source |
|---|---|
| us-west-2 | `https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/<version>/terraform/idp-terraform-<version>.zip` |
| us-east-1 | `https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/<version>/terraform/idp-terraform-<version>.zip` |
| eu-central-1 | `https://s3.eu-central-1.amazonaws.com/aws-ml-blog-eu-central-1/artifacts/genai-idp/<version>/terraform/idp-terraform-<version>.zip` |
| ca-central-1 | `https://s3.ca-central-1.amazonaws.com/aws-bigdata-blog-replica-ca-central-1/artifacts/genai-idp/<version>/terraform/idp-terraform-<version>.zip` |

The newest module's URL in a Region is the `moduleUrl` of the pointer beside it,
`.../artifacts/genai-idp/terraform/idp-terraform-latest.json` in the same bucket. If
that pointer is not present in your Region's bucket, no Terraform module has been
published there yet; you can build and publish one yourself with
`idp-cli publish --terraform` (see [IDP CLI](./idp-cli.md#publish)).

You do not need a checkout of this repository to deploy a published module from your
own root configuration. The module declares no provider blocks of its own, so it uses
the `aws` provider your root configuration sets up (and the `time` provider, which
needs no settings), as the example under
[Your own root configuration](#your-own-root-configuration) shows.

The published zip is the only form the module is distributed in. It has no public
Terraform Registry entry, and it cannot be used as a `git::` source, because the
module is generated from the templates when a release is published and is not
committed to the repository. To get `version` constraints in your own configuration,
upload the zip to a private registry; see
[Publishing the module to a private registry](#publishing-the-module-to-a-private-registry).

A plain HTTPS module source is fetched without AWS credentials, so it works only for
an object that is publicly readable. For a module you published to a private bucket,
prefix the URL with `s3::` and use the dash form of the S3 host
(`s3::https://s3-<region>.amazonaws.com/<bucket>/<key>`), which makes Terraform fetch
it with your AWS credentials. Terraform's S3 getter reads the dotted form
(`s3.<region>.amazonaws.com`) as a bucket named `s3`. The `s3::` getter signs every
request, so for an object in another account's public bucket it needs your own
identity policy to allow `s3:GetObject` on it; use the plain HTTPS URL for a public
module. `idp-cli deploy --terraform` needs neither: it downloads the module itself
and points Terraform at the extracted copy (see
[With `idp-cli deploy --terraform`](#with-idp-cli-deploy---terraform)).

### Verifying the archive

Terraform does not check the checksum of a module archive it downloads. If you want
to verify the module, download the archive and its checksum yourself and compare them:

```bash
url="https://s3.<region>.amazonaws.com/<bucket>/<prefix>/<version>/terraform/idp-terraform-<version>.zip"
curl -fsSLO "$url"
curl -fsSLO "$url.sha256"
sha256sum "idp-terraform-<version>.zip"   # on macOS: shasum -a 256
cat "idp-terraform-<version>.zip.sha256"
```

The two hexadecimal digests must be identical. The `sha256` field of
`idp-terraform-latest.json` carries the same value for the newest module.

Verifying a file you downloaded says nothing about the copy `terraform init` downloads
later. To deploy exactly the bytes you verified, extract the archive into a directory
in your configuration and use that directory as the module source:

```bash
mkdir -p modules/idp-<version>
unzip -q "idp-terraform-<version>.zip" -d modules/idp-<version>
```

```hcl
module "idp" {
  source = "./modules/idp-<version>"
  # ...
}
```

### The versions index

`idp-terraform-versions.json` lists every module version published to that bucket and
prefix, so you can find an older release without knowing its URL. The latest pointer
names only the most recent publish and is overwritten by the next one; the index keeps
every entry. It looks like this:

```json
{
  "schemaVersion": 1,
  "versions": [
    {
      "version": "0.6.15",
      "moduleKey": "artifacts/genai-idp/0.6.15/terraform/idp-terraform-0.6.15.zip",
      "sha256": "<64 hexadecimal digits>",
      "releaseDate": "2026-11-20"
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `schemaVersion` | `1`. A reader refuses any other value instead of guessing at it |
| `versions` | one entry per version, ordered by the numeric `X.Y.Z` and then by the full version string, so `0.6.9` comes before `0.6.10` |
| `version` | the version the module was published as |
| `moduleKey` | the object key of that version's zip, in the same bucket as the index. The module URL is `https://s3.<region>.amazonaws.com/<bucket>/<moduleKey>` |
| `sha256` | the SHA-256 of the zip, the same value as its `.zip.sha256` file |
| `releaseDate` | the UTC date the entry was written: the release's publish date for a release version, the latest republish for a pre-release, and the last-modified date of the `.zip.sha256` file for an entry the first index was seeded with |

Entries record an object key rather than a full URL, so an index copied to a
replicated bucket points at that bucket's own copy of each zip. The index does not
record a minimum `idp-cli` or SDK version. The module has no tested minimum, and a
`deploy --terraform` from a newer CLI is how older modules are deployed today.

A **release version** (`X.Y.Z`, such as `0.6.15`) is immutable. If you publish it a
second time with a module whose checksum differs from the one in the index, the module
publish is refused before any module object is written, so the zip, its checksum file,
the index and the pointer stay as they were. The zip itself is also written
conditionally (`If-None-Match: *`): if its key already holds different bytes, the
publish is refused there, even when the index has no entry for the version (for
example, a release published by an SDK that kept no index, or a publish that stopped
after writing the zip). Republishing identical bytes succeeds. The module is published
after the CloudFormation templates, so a refused republish has already replaced that
version's templates under `<prefix>/<version>/`. Re-cut the release as a new version
rather than republishing it. A
**pre-release version** (anything else, such as `0.6.16.dev1`) can be republished
with new contents, and its entry is replaced. Development builds work this way,
because the source tree's `VERSION` stays the same across many builds.

Publishing updates the index with an S3 conditional write. The write only succeeds if
the object is still the one the publish read (`If-Match` on its ETag), or, for a new
index, if no object exists yet (`If-None-Match: *`). If another publish changes the
index in between, the write fails, and the publish reads the index again and retries,
so two concurrent publishes cannot drop each other's entries. A publish that keeps
losing that race gives up after a few attempts and reports it. Conditional writes
need a botocore whose S3 `PutObject` has both `If-Match` and `If-None-Match`.
botocore 1.35.99 and later have both; 1.35.5 has only `If-None-Match`. With an older one the module publish
is refused before it writes anything. The index is written before the latest pointer, so the pointer never names a
version the index lacks.

The first publish to a bucket that has no index yet creates one. That first index
also lists the versions already in the bucket, found from their `.zip.sha256` files
under `<prefix>/<version>/terraform/`, with the date each file was last modified.

### Pinning a version

`idp-cli deploy --terraform` deploys the latest module by default. To deploy a
specific published version instead, pass `--terraform-module-version`:

```bash
idp-cli deploy --terraform --terraform-module-version 0.6.15 \
    --stack-name my-idp --admin-email you@example.com --region us-west-2
```

The CLI looks the version up in the Region's versions index (the headless or GovCloud
index with `--headless` or `--govcloud`), downloads the zip at that entry's key, and
refuses to continue if the zip's SHA-256 differs from the index entry. It writes
nothing before that check. Terraform then runs the copy the CLI checked, extracted
into `.idp-module/` in the deployment directory, as on the default latest-pointer
deploy. In your own root configuration, `terraform init` downloads the module itself
and does not verify it; to apply exactly the bytes you verified there, use an
extracted copy as the source, as in [Verifying the archive](#verifying-the-archive). `--terraform-module-version` cannot be combined with
`--terraform-module-url` or with `--from-code`, which name the module themselves.
In the SDK, pass `module_version` to `client.stack.deploy_terraform` together with
`pointer_url`. The index is read from beside the pointer.

From your own root configuration, take the `moduleKey` from the index and use its URL
as the `source`, as described above. Publishing never replaces the zip at a release
version's key with different bytes. Anyone with write access to the bucket still can,
which is why the checksum is worth checking.

### Publishing the module to a private registry

A private module registry gives your configurations `version` constraints and
upgrade tooling for this module, without a public listing. ⚠️ The recipes below
follow the registries' documented upload interfaces and **have not been tested
against a live registry**. Check them against your registry's documentation.

The zip's root is the module root. It holds the root `.tf` files, `idp-terraform.json`,
the nested modules under `modules/`, and Lambda archives under `zips/` that the module
reads through `path.module`. Upload the whole tree unchanged, and do not repackage only
the `.tf` files. Tag each upload with the version from the versions index, so a
registry version always matches a published, checksummed zip:

The download below assumes a publicly readable bucket. For a private one, copy the
two objects with `aws s3 cp` instead.

```bash
version=0.6.15
url="https://s3.us-west-2.amazonaws.com/<bucket>/artifacts/genai-idp/$version/terraform/idp-terraform-$version.zip"
curl -fsSLO "$url" && curl -fsSLO "$url.sha256"
sha256sum -c "idp-terraform-$version.zip.sha256"
mkdir -p "$version/idp" && unzip -q "idp-terraform-$version.zip" -d "$version/idp"
```

**HCP Terraform or Terraform Enterprise.** Registries that publish through the API
take a gzipped tarball of the module root. Create the module once (a `registry-modules`
resource named, for example, `idp` with provider `aws`), then for each release create a
module version and upload the tarball to the upload link the API returns:

```bash
tar -C "$version/idp" -czf "idp-$version.tar.gz" .
# POST /api/v2/organizations/<org>/registry-modules/private/<org>/idp/aws/versions
#   {"data": {"type": "registry-module-versions", "attributes": {"version": "0.6.15"}}}
# then PUT the tarball to data.links.upload from that response:
curl -fsS -X PUT --upload-file "idp-$version.tar.gz" "<upload link>"
```

```hcl
module "idp" {
  source  = "app.terraform.io/<org>/idp/aws"
  version = "~> 0.6.15"
  # ...
}
```

**JFrog Artifactory.** With a Terraform module repository and the JFrog CLI configured
for it (`jf terraform-config`), publish from inside the extracted module root:

```bash
cd "$version/idp"   # the directory name, idp, is the module name
jf terraform publish --namespace <namespace> --provider aws --tag "$version"
```

The module is then addressed as `<artifactory-host>/<repository>__<namespace>/idp/aws`,
with a `version` constraint. Before relying on it, check that the published version
holds the nested `modules/` directories and `zips/` inside the one `idp` module, by
running `terraform init` against it and listing `.terraform/modules/`. A packaging that
splits them out or drops `zips/` gives a module that does not plan.

Whichever registry you use, keep a copy of the `.zip.sha256` beside each version you
upload. The registry stores the bytes you gave it, and the checksum is what ties them to
the published release.

### Generating the module with your own approved modules

If your organisation allows Terraform only through its own approved modules, for
example an approved S3 bucket module rather than raw `aws_s3_bucket` resources, you can
generate the module yourself with a translator **plug-in** instead of rewriting the
published one after every release. A plug-in is a small Python file you write. It
names the CloudFormation types it handles, and for each resource of those types it
returns the `module` block to write (the module's source and arguments) and which of
the module's outputs stand for the resource's attributes. The translator writes every
other type exactly as the published module has it, adds the `count` for a resource
that has a CloudFormation condition, and makes every reference to the resource, IAM
policy documents and `depends_on` included, read your module's outputs.

⚠️ **A plug-in is code, and the translator runs it.** Loading one executes it with the
permissions of whoever runs the translator. Use only a plug-in you have reviewed as you
would any script you run.

Translate the published main template of the release you want, with its nested
templates fetched from S3 by the AWS credentials of your shell, from a clone of this
repository at that release's tag (a release whose translator has the `--plugin`
option):

```bash
cd terraform/translator
python3 -m idp_tf.cli <published idp-main.yaml> \
    --nested-cache ./nested-templates \
    --label-template <published idp-main.yaml> --version <version> \
    --plugin /path/to/your_plugin.py \
    --out ./idp-module
```

For every release after the first, regenerate from your **own** previous module, so
the translator writes the `moved` blocks your state needs. Keep the module you
generated last time (here `./idp-module-previous`, the directory or the zip you
deployed) and pass both its manifest and the module itself:

```bash
cd terraform/translator
python3 -m idp_tf.cli <published idp-main.yaml> \
    --nested-cache ./nested-templates \
    --label-template <published idp-main.yaml> --version <version> \
    --plugin /path/to/your_plugin.py \
    --previous-manifest ./idp-module-previous/idp-terraform.json \
    --previous-module ./idp-module-previous \
    --out ./idp-module
```

Pass the manifest your plug-in run produced, not the published release's
`idp-terraform.json`: the published one records the hand-mapped addresses
(`aws_s3_bucket.input_bucket`) rather than your module calls, so against it the
translator warns that each claimed resource will be destroyed and writes no `moved`
block for it. Without `--previous-manifest`, nothing carries `renames.yaml` or an
earlier release's moves forward, so a resource a release renames is planned as a
delete and a create; without `--previous-module`, a nested stack whose `count`
changed gets no `moved` block (see
[the translator's documentation](../terraform/README.md#moved-blocks-and-the-rename-table)).

Then deploy `./idp-module` like the published module: point your root configuration's
`source` at it, or package it as in
[Publishing the module to a private registry](#publishing-the-module-to-a-private-registry).
The interface, a worked example for `AWS::S3::Bucket` with a minimal local module, and
what is checked are described in
[the translator's documentation](../terraform/README.md#plug-ins-a-deployers-module-for-a-resource-type).

Two limits apply. The module's own custom-resource bridge, including its S3 bucket, is
written by the translator rather than translated from a template, so a plug-in does
not replace it. And switching an existing deployment to a plug-in changes the
Terraform address of every resource the plug-in handles, and the translator writes no
`moved` blocks for that; use a plug-in from the first deployment, or write `moved`
blocks for those resources yourself.

⚠️ **The check that refuses a plan which deletes or replaces data runs only inside
`idp-cli deploy --terraform`.** It reads `statefulAddresses` and `retainedAddresses`
from the module's `idp-terraform.json` and stops before applying. A plain `terraform
apply` from your own root configuration, which is where a plug-in module is usually
deployed, runs no such check: Terraform applies the plan it shows. Before applying a
regenerated plug-in module from your own configuration, run the `jq` check in
[Reviewing a plan before it is applied](#reviewing-a-plan-before-it-is-applied) over
the saved plan, which prints every protected resource the plan would delete.

## Deploying

There are two ways to deploy. Writing your own root configuration gives you full
control over the backend, provider settings and how the deployment fits into the rest
of your Terraform. `idp-cli deploy --terraform` writes a root configuration for you
and applies it, which is quicker for a trial or a test deployment.

### Your own root configuration

The module has two required variables, `stack_name` and `admin_email`. Every other
variable has a default. A complete minimal configuration is:

```hcl
terraform {
  required_version = ">= 1.7.0"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = ">= 6.72.0, < 7.0.0"
    }
  }

  # Recommended for any deployment you keep. Replace with your own backend.
  # use_lockfile needs Terraform 1.10 or later (every OpenTofu release the
  # module supports has it); on Terraform 1.7 to 1.9, replace it with
  # dynamodb_table = "<lock table>".
  # backend "s3" {
  #   bucket       = "<state bucket>"
  #   key          = "idp/terraform.tfstate"
  #   region       = "us-west-2"
  #   use_lockfile = true
  # }
}

provider "aws" {
  region = "us-west-2"
}

module "idp" {
  source = "https://s3.us-west-2.amazonaws.com/aws-ml-blog-us-west-2/artifacts/genai-idp/<version>/terraform/idp-terraform-<version>.zip"

  stack_name  = "idp-tf"
  admin_email = "admin@example.com"
}

output "web_ui_url" {
  value = module.idp.ApplicationWebURL
}
```

Then run:

```bash
terraform init
terraform plan -out idp.tfplan
terraform apply idp.tfplan
```

The module's version constraints on the providers apply in addition to yours, so the
constraints above only need to be compatible with them. The S3 backend's
`use_lockfile` setting is newer than the module's Terraform floor: it needs Terraform
1.10 or later, and an older release refuses the backend block. On Terraform 1.7 to
1.9, lock the state with a DynamoDB table (`dynamodb_table`) instead.

The module's outputs keep the CloudFormation output names (`module.idp.ApplicationWebURL`,
`module.idp.S3InputBucketName`, `module.idp.StateMachineArn`, and so on); its
`outputs.tf` lists them all.

#### Tagging the deployment

The module has a `tags` variable, a `map(string)` that is empty by default. It plays
the role of CloudFormation stack tags. Set it on the module and give the same map to
the `aws` provider's `default_tags`:

```hcl
locals {
  idp_tags = { CostCenter = "42", Owner = "document-team" }
}

provider "aws" {
  region = "us-west-2"
  default_tags {
    tags = local.idp_tags
  }
}

module "idp" {
  # ...
  tags = local.idp_tags
}
```

`default_tags` is what tags every resource the module creates. The module's `tags`
variable carries the same map into the module, where only a module generated in one of
the translator's comparison modes (which still write `awscc` resources, which have no
`default_tags`) merges it into those resources; pass it anyway, so a later module that
reads it gets it.

A tag key a template sets on a resource itself, such as `Name` on the Lambda security
group, keeps the template's value, as it does with `default_tags`. Keys starting with
`aws:` are refused at plan, because AWS reserves them. OpenSearch Serverless
collections accept tags only when they are created, so a collection gets the tags the
module has when it is created, and a later change to `tags` does not change them,
rather than replacing the collection and its vector index; that holds on the
`awscc` path, and `hashicorp/aws` tags a collection in place. With `tags` left empty,
the module plans exactly what it did before it had the variable.

Two limits follow from how the tags are applied. `default_tags` also tags the
module's S3 objects (the label stack's template and the resource directory), and S3
allows an object at most 10 tags, so keep the map to 10 tags; `idp-cli` refuses more.
And `default_tags` applies on the next plan after you change it, to every resource,
so emptying it removes the tags it added.

As with a CloudFormation deployment, the first apply sends a temporary password to
`admin_email`, and a second email asks you to confirm the alerts subscription. Confirm
it, or alarm notifications reach nobody (see
[Who receives the alerts](./monitoring.md#who-receives-the-alerts)).

A first apply of the full stack takes roughly half an hour. Terraform does not roll
back a failed apply the way CloudFormation rolls back a failed stack: what was created
stays in state. Fix the cause and run `terraform apply` again, or run
`terraform destroy`.

#### Reviewing a plan before it is applied

`idp-cli deploy --terraform` plans, checks and applies in one invocation, and has no
option to stop after the plan. Where a change must be reviewed and approved before it
is applied, run the steps from your own root configuration and apply the saved plan
file, so that what is applied is exactly what was reviewed:

```bash
# Plan job. $ARTIFACTS is storage your pipeline keeps between jobs, where the
# apply job below saves the manifest of the module it applied. On a first
# deployment there is none: copy the new module's manifest after init instead.
cp "$ARTIFACTS/idp-terraform.applied.json" idp-terraform.previous.json
terraform init
terraform plan -out=idp.tfplan
terraform show -json idp.tfplan > idp-plan.json

# Every planned deletion or replacement of a resource that holds data, that
# CloudFormation would retain, or that the module forgets (a renamed custom
# resource), in the deployed module or the new one, which is what idp-cli's own
# check refuses:
jq -r --slurpfile old idp-terraform.previous.json \
      --slurpfile new .terraform/modules/idp/idp-terraform.json '
  ([$old[0], $new[0]]
     | map((.statefulAddresses // []) + (.retainedAddresses // [])
           + (.forgottenAddresses // [])) | add)
    as $protected
  | .resource_changes[]
  | select(.change.actions | index("delete"))
  | select((.address | gsub("\\[[^]]*\\]"; "") | ltrimstr("module.idp."))
      as $bare | $protected | index($bare))
  | "\(.change.actions | join(",")) \(.address)"' idp-plan.json

# Apply job, after approval, from the same configuration and lock file
terraform init
terraform apply idp.tfplan
# Keep the manifest of the module just applied, for the next plan job.
cp .terraform/modules/idp/idp-terraform.json "$ARTIFACTS/idp-terraform.applied.json"
```

The `jq` command prints nothing when the plan deletes and replaces none of those
resources; an action of `delete,create` or `create,delete` is a replacement. It
reads both manifests because a resource whose address changes, such as a bucket a
plug-in now writes as a module or one renamed with no `moved` block, is protected
under its old address only in the deployed module's manifest: the new manifest
names the new address, so checking it alone reports nothing while the plan
deletes the bucket. `idp-cli` checks the same union. The deployed manifest comes
from the apply job rather than from `.terraform/` in the plan job's workspace,
because a reused workspace in which an earlier plan was rejected already holds
the new, unapplied module there, and a clean checkout holds none. The command
assumes the module block is named `idp`, as in the example above. Review the rest of
the plan as for any change (`terraform show idp.tfplan` prints it readably).

A saved plan file holds every input value, sensitive ones included, so store it as a
protected artifact and delete it after the apply. Terraform refuses to apply a saved
plan once the state has changed since the plan was made, so a plan that waited for
approval while something else was applied has to be made again.

#### Using the module beside your own resources

Three things behave differently from an ordinary module when the `module "idp"` block
shares a root configuration with your own resources.

**Inputs that a template condition reads must be known at plan time.** The
templates' conditions become `count` and `for_each` expressions, and Terraform must
know those when it plans. An input such as `reporting_bucket_name` decides whether the
module creates a bucket of its own, so setting it to an attribute that is not known
until apply (`reporting_bucket_name = aws_s3_bucket.analytics.id`, for a bucket
created in the same apply) leaves the condition unknown, and `terraform plan` fails
with `Invalid count argument` or `Invalid for_each argument`.
`cognito_email_ses_identity_arn` is another: it decides whether the user pool's
`email_configuration` sends through Amazon SES, so create or verify the SES identity
in an earlier apply and pass its ARN as a value known at plan time (see
[Sending Cognito's emails through Amazon SES](./deployment.md#sending-cognitos-emails-through-amazon-ses)).

The same holds for an input that only a nested module's conditions read, which is
easier to miss because no condition in the root module names it. `log_level` and
`waf_allowed_ipv4_ranges` are in that position: they decide inside the API resolver
stack whether the API's access logs and its web ACL exist, so each must be known at
plan time. The headless module has no API resolver stack, so neither applies there.

`vpc_id` can come from a VPC created in the same apply. The pattern stack asks only
whether it is empty, and the template's `DeployInVPCRequiresParams` rule (below)
refuses an empty `vpc_id` whenever `deploy_in_vpc = "true"`, so the module answers
that question without the value: with `deploy_in_vpc = "true"` the pattern stack
creates its VPC-only resources, and with `"false"` it creates none and is given an
empty `vpc_id` whatever you set.

The other inputs that only nested conditions read,
`pattern2_custom_classification_model_arn`, `pattern2_custom_extraction_model_arn`,
`enable_ecr_image_scanning` and `s3_vpc_endpoint_dns_name_override`, decide only
attribute values (a list in a policy or a schema, an image-scanning setting, an
environment variable), not whether a resource exists. `lambda_subnet_ids` and `lambda_security_group_id` decide nothing
and can come from resources created in the same apply. Create anything whose
identifier feeds an input listed here in an earlier apply, or, for a value you choose
yourself such as a bucket name, pass it to the module as a literal.

**The template's `Rules` are refused at plan.** These are the cross-parameter checks
CloudFormation applies when a stack is submitted, such as "`VpcId` is required when
`DeployInVPC=true`" and "the S3 VPC endpoint's id and DNS name are supplied
together". Each rule becomes a `terraform_data` resource in the root module's
`rules.tf`, named `cfn_rule_<rule>`, with one precondition per assertion, so a
combination CloudFormation refuses fails `terraform plan` with that assertion's
description as the error, before anything is created:

```text
Error: Resource precondition failed
...
VpcId is required when DeployInVPC=true
```

Preconditions are used rather than variable validations because a validation that
reads a second variable needs Terraform 1.9, and the module supports 1.7. A
precondition whose inputs are not known at plan time, such as a `vpc_id` taken from
a VPC created in the same apply, is checked during the apply instead. It still
refuses an empty value then, but by that point resources that do not wait on the
check may already have been created, so a value that could turn out empty at apply
is better checked in your own configuration.

The translator declares a variable with the suffix `__cond` for every input a
condition reads, in each module of the tree, so this lists them (a nested module's
variable can be named differently from the root input that feeds it):

```bash
grep -rho 'variable "[a-z0-9_]*__cond"' --include=variables.tf .terraform/modules/idp | sort -u
```

In a directory `idp-cli deploy --terraform` wrote, the module is in `.idp-module`
instead of `.terraform/modules/idp`.

Those `__cond` variables are how the module passes known values to its nested
modules, and setting one yourself is not a dependable way around the rule: it is read
only by the conditions of the module that declares it, and the input still reaches
the nested modules with its unknown value, so a condition there stays unknown.

**Do not put `depends_on` on the `module "idp"` block.** The module reads the
Region, partition and account from data sources, and several conditions compare them
(whether the partition is GovCloud, for example), so those conditions also decide
`count`. Terraform defers every data source inside a module that has `depends_on`
until apply whenever what it depends on has changes to make, which on a first apply is
always, so those conditions are unknown at plan time and the plan fails the same way.
Pass the outputs or attributes of the resources the module needs as its inputs
instead, within the rule above; Terraform orders the work by those references. A resource of yours that
must wait for the deployment can still carry `depends_on = [module.idp]` itself.

**The module's provider constraints apply to the whole root configuration.**
Terraform installs one version of each provider for a root configuration, chosen to
satisfy every constraint in it, so the `aws` constraint in the module's
`versions.tf` binds every resource in your root, not only the module's. A root that
pins `aws` to a major version outside the module's range cannot run `terraform init`
with the module. Deploy the module from a root configuration of its own in that case,
and read its outputs from your other configurations with a `terraform_remote_state`
data source.

### With `idp-cli deploy --terraform`

`idp-cli` can write and apply a root configuration for you:

```bash
idp-cli deploy --terraform \
    --stack-name idp-tf \
    --admin-email admin@example.com \
    --parameters "MaxConcurrentWorkflows=50,LogLevel=INFO"
```

To deploy from your own checkout instead of a published release, add `--from-code .`:
it builds and publishes the templates and the Terraform module to your artifact bucket
first, exactly as `idp-cli publish --source-dir . --terraform` does, then deploys that
module.

```bash
idp-cli deploy --terraform --from-code . \
    --stack-name idp-tf \
    --admin-email admin@example.com
```

The command writes a directory, `./idp-terraform/<stack-name>` by default, containing
a `main.tf` with the `aws` provider configured for the Region (and the `awscc`
provider too, for a module published before the module stopped using it) and a
`module "idp"` block, plus a `terraform.tfvars` holding your settings and an
`idp-cli-parameters.json` recording them by CloudFormation parameter name. Both files
can hold sensitive values and are created readable by their owner only.

The module zip is downloaded once, by `idp-cli`, and extracted into `.idp-module/` in
that directory, which `main.tf` names as the module's `source`. Terraform reads a
local module in place, so `terraform init` makes no module download (it can still
download providers), needs no access to the
module's bucket, and runs exactly the bytes `idp-cli` checked against the pointer's or
the versions index's `sha256` (a module named with `--terraform-module-url` has no
checksum to check against). An S3 module URL is read with your AWS credentials
first, so a module in a private bucket works; if S3 refuses that read (`AccessDenied`
or 403), the same object is read again unsigned, so a public module works even when
your identity policy grants no `s3:GetObject` on another account's bucket. If both
reads fail, the error names both. A redeploy replaces `.idp-module/` whole, by extracting the new module beside it, rewriting `main.tf` to record
its sha256, and only then swapping the two with renames. If a deploy is interrupted,
the next deploy or `delete --terraform` first makes `.idp-module/` the module
`main.tf` records, finishing the swap or undoing it, before running `terraform init`. `.idp-module/` belongs to the deployment
directory as `.terraform/` does: keep it with the directory, because
`delete --terraform` runs `terraform init` against it. A directory an earlier
`idp-cli` initialised from an `s3::` source switches to the local copy on its next
deploy. That deploy runs `terraform init -upgrade` once, because the directory
records the module it was initialised with by URL rather than by digest. The module's path
changes with it, so the first plan after the switch can show in-place updates to the
`filename` of Lambda functions whose code ships inside the module; the code itself is
unchanged.

This changes only how the module zip is read. The S3 objects the module refers to,
such as the Lambda code published beside it, are read during `apply` by the AWS
services that use them, as for a CloudFormation deployment, so the [prerequisite](#prerequisites) about reading the module's bucket still applies to them.

It then runs, in that directory:

1. A check of the binary: OpenTofu before 1.10 is refused, naming the reason, and
   nothing runs. Terraform's version is left to the module's `required_version`.
2. `terraform init`, with `-upgrade` only when the module differs from the one the
   directory was last initialised with. The module is compared by the sha256 of its
   zip, not by its `source`, which is always `./.idp-module`. A new module can raise a
   provider's minimum version, and `init` without `-upgrade` then fails against the
   existing `.terraform.lock.hcl`. Otherwise the providers stay at the versions
   recorded there instead of moving to the newest release the module allows on every
   deploy.
3. `terraform plan -out=<file>`, then `terraform show -json` on that plan.
4. A check of the plan. If any change deletes or replaces a resource that holds data
   or that CloudFormation would have retained, the command stops, lists those
   addresses, and applies nothing. The module's `idp-terraform.json` lists both,
   for the installed module and the new one: `statefulAddresses` is every bucket,
   table, user pool, KMS key, knowledge base and data source, OpenSearch Serverless
   collection, secret and vector-store resource, and `retainedAddresses` every
   resource with `DeletionPolicy: Retain`. Replacing one of these loses its data.
   `statefulAddresses` also lists the two resources a deploy-time custom resource
   writes part of, the settings parameter and the Cognito app client: replacing the
   client would change the client id the Web UI is built with.
   `forgottenAddresses` lists the renamed custom resources the module forgets
   (see [What keeps an upgrade from replacing a resource](#what-keeps-an-upgrade-from-replacing-a-resource)),
   whatever their type: deleting one would run the old release's Delete handler.
   The check is stricter than CloudFormation in one case: a parameter change that
   turns off a feature deletes that feature's tables or buckets under
   CloudFormation, and is refused here until you confirm it.
   `--terraform-allow-replace-stateful` applies such a plan anyway.
5. `terraform apply` of exactly that saved plan. The plan file is removed afterwards,
   because it holds your settings too.
6. After an upgrade from a module before 0.6.16 onto 0.6.16 or later, one more
   `terraform plan`, because such an upgrade can finish with a role missing one of
   its inline policies (see
   [What keeps an upgrade from replacing a resource](#what-keeps-an-upgrade-from-replacing-a-resource)).
   If all that plan does is create `aws_iam_role_policy` resources, the command
   logs each one and applies that saved plan, then plans once more to confirm none
   is left to create. A plan that also changes anything else is not applied: the
   command warns, naming each policy, and tells you to run the same deploy again.
   The deploy you run next is not an upgrade across 0.6.16, so it does not check
   again: run `terraform plan` in the directory afterwards to confirm nothing is
   left to create. The check needs the version of
   the module the deployment was on, which the command reads from `.terraform/` in the
   directory or, without it, from `.idp-module/`. When an update can read neither (a
   new directory pointed at an existing state), the command warns
   that the check did not run and, if the deployment was ever on a module before
   0.6.16, asks you to run `terraform plan` yourself. A directory a deploy has run in
   keeps `.idp-module/`, so it decides the check on every later deploy. If the
   follow-up plan itself fails, that is a warning too: the apply has already
   succeeded.

The options are:

| Option | Meaning |
|---|---|
| `--terraform` | deploy with Terraform instead of CloudFormation |
| `--stack-name` | the deployment name, which becomes `stack_name` |
| `--admin-email` | the administrator's email address, which becomes `admin_email` |
| `--parameters "K=V,K2=V2"` | settings by their CloudFormation parameter names, as on the CloudFormation path; an unknown name is an error |
| `--tags "K=V,K2=V2"` | tags for every taggable resource, as CloudFormation stack tags are: `main.tf` gives them to the module's `tags` variable and to the `aws` provider's `default_tags` (see [Tagging the deployment](#tagging-the-deployment)), and `terraform.tfvars` records them. Passing tags replaces the deployment's tags; omitting them keeps the ones `terraform.tfvars` in the directory holds from the previous deploy, as a CloudFormation update keeps a stack's. A deploy from a new directory has no record of earlier tags, so pass them again there. At most 10 tags (see [Tagging the deployment](#tagging-the-deployment)); a module published before the module had a `tags` variable refuses them |
| `--terraform-module-url URL` | the module source URL; by default the CLI uses the latest published module for the Region, chosen the same way the CloudFormation deploy chooses its default template |
| `--from-code DIR` | build the templates from a local checkout, publish them with the Terraform module (`idp-cli publish --terraform`), and deploy that module. The build options `--bucket-basename`, `--prefix`, `--public`, `--build-max-workers`, `--clean-build` and `--no-validate-template` apply as on the CloudFormation path. With `--headless` or `--govcloud` it builds and deploys that variant's module. It cannot be combined with `--terraform-module-url` |
| `--headless` / `--govcloud` | use the latest headless or GovCloud module instead of the standard one; they cannot be combined with each other or with `--terraform-module-url`, and `--admin-email` is ignored with `--headless` |
| `--terraform-dir DIR` | the directory to write, instead of `./idp-terraform/<stack-name>` |
| `--terraform-bin` | `terraform` or `tofu` |
| `--terraform-assume-role-arn ARN` | an IAM role both providers assume, written into the provider blocks of `main.tf` in each provider's own `assume_role` syntax (a block for `aws`, and an attribute for `awscc` where `main.tf` still has that provider), so the resources are created as that role instead of as you. You need `sts:AssumeRole` on it. The role needs permission to create, change and delete every resource the deployment creates, including `iam:CreateRole`/`iam:PassRole` on the roles the module creates; a module published before the module stopped using `awscc` also needs the Cloud Control actions. A new deployment names every role starting with the deployment name (`stack_name`); a deployment first applied with an earlier module keeps the names its roles were created with (Terraform's generated `terraform-<timestamp>` names among them), because an upgrade does not rename a role, so a role scoped to a name prefix must also cover those. If its role creation is conditioned on a permissions boundary, as the [CloudFormation service role](../iam-roles/cloudformation-management/README.md)'s is, pass that boundary as `PermissionsBoundaryArn` in `--parameters` so the module attaches it to every role it creates |
| `--terraform-allow-replace-stateful` | apply even if the plan deletes or replaces a resource that holds data or that CloudFormation would retain, losing its data; without it such a plan is refused and nothing is applied. `--terraform-allow-replace-retained` is the earlier name and still works |
| `--terraform-state local\|s3` | where Terraform keeps the state. `s3` keeps it in an encrypted, versioned S3 bucket that `idp-cli` creates and locks it with a DynamoDB table, and moves a local state already in the directory into it first; `local` keeps it in `terraform.tfstate` in the directory. Without the option, a new directory gets `s3` and a directory a deploy has already used keeps the backend it has; see [Keeping the state in S3](#keeping-the-state-in-s3) |
| `--terraform-plan-only` | make and check the plan, write it as text to `idp-cli-plan.txt` in the directory (readable by you only, kept until you delete it, and naming resources and their attribute values), print what it would change, and stop. Nothing is applied, the state is put back as it was, a local state is not moved into S3, and no state bucket or lock table is created: a directory whose S3 backend does not exist yet is refused; see [Checking an upgrade before it runs](#checking-an-upgrade-before-it-runs) |
| `--wait` | accepted as on the CloudFormation path |

`--parameters` takes CloudFormation names, not Terraform variable names. The CLI maps
each one to its variable through the `idp-terraform.json` file shipped in the module,
so `--parameters` lines you already use with CloudFormation deployments work
unchanged.

A new deployment keeps its Terraform state in S3 (see
[Keeping the state in S3](#keeping-the-state-in-s3)), unless you pass
`--terraform-state local` or put a backend of your own in the directory first. A
deployment made with an earlier `idp-cli`, whose state is a local `terraform.tfstate`
in the directory, keeps it there until you deploy it once with `--terraform-state s3`,
which moves it. With a local state, keep the directory: it is the only record
Terraform has of what it deployed, and without it neither `idp-cli` nor Terraform can
update or delete the deployment. A first deploy, one that finds no state, of a name
whose [label stack](#the-read-only-label-stack) already exists is refused before
anything is planned: the deployment's state is in another directory or backend, and a
plan here would create every resource a second time. To use a backend
of your own, create the directory before the first deploy and put a
`terraform { backend "..." { ... } }` block in a file of its own, such as `backend.tf`.
`idp-cli` writes `main.tf` itself and marks it with a comment; it does not overwrite a
`main.tf` or a `backend.tf` it did not write. A deploy into such a directory whose
backend already holds the deployment's state, including a `backend "local"` whose
`path` is not `terraform.tfstate`, runs as an update, with the checks only an update
runs.

#### Keeping the state in S3

`idp-cli deploy --terraform` keeps the state of a new deployment in S3 instead of in
the directory (`--terraform-state s3` asks for it explicitly), so the deployment
survives the loss of the directory and a second operator, whose credentials are in the
same account, can deploy from another directory against the same state:

```bash
idp-cli deploy --terraform --terraform-state s3 \
  --stack-name idp-tf --admin-email you@example.com --region us-east-1
```

Before it writes anything into the directory, `idp-cli` makes sure two resources exist
in the deployment's Region and in the account of the credentials running it, creating
them when they are missing:

- **The state bucket**, `idp-tf-<stack-name>-<account-id>-<region>` (the stack name
  lowercased). A new bucket gets a public access block with all four settings on,
  versioning, SSE-S3 default encryption, and a bucket policy that denies every request
  not made over TLS, because the state holds the deployment's settings and some of its
  outputs (the MCP client secrets, for example) in clear. The state object is
  `<stack-name>/terraform.tfstate`.
- **The lock table**, a DynamoDB table named `idp-tf-lock-<stack-name>` with the
  `LockID` key the S3 backend uses, billed on demand.

`idp-cli` then writes `backend.tf` in the directory with `bucket`, `key`, `region`,
`encrypt = true` and `dynamodb_table`, marked as written by `idp-cli`, and rewrites it
on every deploy with `--terraform-state s3`.

The lock is the DynamoDB table rather than the S3 backend's own `use_lockfile`,
because `use_lockfile` needs Terraform 1.10 and the module supports Terraform 1.7
and later; two operators whose binaries locked in different ways would not exclude each
other, so every deploy uses the table. Terraform 1.11 and later print a deprecation
warning for `dynamodb_table`; the lock still works.

A later deploy reuses both. The bucket must belong to your account: a bucket of that
name in another account is refused and nothing is written to it. A reused bucket is
never recreated or emptied. Of its four protective settings, a deploy applies only one
the bucket lacks entirely, which finishes a creation an earlier deploy was interrupted
in. A setting someone changed is left as it is, with a warning, for versioning
(suspended), the public access block (any of its four settings off) and the bucket
policy (one without a deny on non-TLS requests). Every call on the bucket names your
account as its expected owner.

`idp-cli delete --terraform` makes the same owner check on the bucket that the
directory's `backend.tf` names, before it runs `terraform init` or changes anything in
the directory. If that bucket belongs to another account, or your credentials cannot
list it, the delete stops with `✗ Error: state bucket <bucket> exists but is not
readable as a bucket of account <account-id> ...` and exits 1. If the bucket no longer
exists, it stops with an error saying there is no state of the deployment to destroy.
Terraform's S3 backend sends no expected owner of its own, so a `terraform` command you
run by hand in the directory does not get this check, and nor does a `backend.tf` you
wrote yourself, which `idp-cli` leaves to you. The check reads `backend.tf` as
`idp-cli` writes it, one setting per line; it does not follow an edit to that file, an
`override.tf` or a `-backend-config` passed through `TF_CLI_ARGS_init`.

**Moving a local state into S3.** Deploy the directory once with
`--terraform-state s3`:

```bash
idp-cli deploy --terraform --terraform-state s3 \
  --stack-name idp-tf --terraform-dir ./idp-terraform/idp-tf --region us-east-1
```

Before it stages the new module, the deploy creates or reuses the bucket and the lock
table as above, copies the local `terraform.tfstate` to a backup file readable by you
only under `~/.idp-cli/terraform-backups/<directory name>-<hash>/`, writes `backend.tf`,
and runs `terraform init -migrate-state -force-copy` with the configuration the state
was applied with. It then compares `terraform state list` against the resources the
local state held. Only when they match does it move `terraform.tfstate` and
`terraform.tfstate.backup` out of the directory into that backup directory, so no copy
of the state's values stays beside your configuration, and it goes on with the deploy
as an update. Delete the backup directory once you no longer need it. The move is
refused, and nothing is written, when the bucket already holds a state for the name
(copying would overwrite it), when the directory has no `main.tf`, and when `terraform
init` recorded a backend for the directory that is configured outside `backend.tf`.
If the migration fails, `backend.tf` is removed again and the local state is left
where it was. `--terraform-plan-only` does not move the state: it plans against the
local one and says the deploy would move it first. Measured on two upgraded
deployments of about 1,800 resource instances each: the move took under a minute,
`terraform state list` was identical before and after, the plan after it was empty,
and the directory kept no state file. Terraform leaves the local `terraform.tfstate`
empty after `-migrate-state`, and `state rm` and `state push` leave
`terraform.tfstate.<timestamp>.backup` copies beside a local state; all of them are
moved into the backup directory.

A directory whose `backend.tf` `idp-cli` wrote must keep being deployed with
`--terraform-state s3` (or without the option); moving the state back to a local file
is refused. A deploy from a new directory with the same stack name uses the same bucket
and state.

The identity running `idp-cli` needs these permissions in addition to the deployment's
own:

| Permission | Resource | Why |
|---|---|---|
| `sts:GetCallerIdentity` | — | the account id in the bucket name, and the owner check on delete |
| `s3:ListBucket` | the state bucket | `HeadBucket` (on deploy and on delete), and the backend listing the state |
| `s3:CreateBucket`, `s3:PutBucketVersioning`, `s3:PutBucketPublicAccessBlock`, `s3:PutEncryptionConfiguration`, `s3:PutBucketPolicy` | the state bucket | creating it, on the first deploy |
| `s3:GetBucketVersioning`, `s3:GetBucketPublicAccessBlock`, `s3:GetEncryptionConfiguration`, `s3:GetBucketPolicy` | the state bucket | checking a reused bucket's settings |
| `s3:GetObject`, `s3:PutObject` | `<bucket>/<stack-name>/terraform.tfstate` | reading and writing the state |
| `dynamodb:CreateTable`, `dynamodb:DescribeTable` | the lock table | creating it, on the first deploy |
| `dynamodb:GetItem`, `dynamodb:PutItem`, `dynamodb:DeleteItem` | the lock table | taking and releasing the lock |

`--terraform-assume-role-arn` does not apply to the backend: the bucket and the table
are created, and the state is read and written, with your own credentials, and the
bucket name carries your credentials' account rather than the role's. Two operators
who assume the same role from different accounts therefore compute different bucket
names and do not share a state; the second one's deploy would plan the whole
deployment as new. A shared state needs operators whose own credentials are in one
account. Each deploy logs the bucket it created or reused.

`idp-cli delete --terraform` deletes neither the bucket nor the table, so the state's
history stays recoverable from the bucket's versions. To remove them once the
deployment is deleted and you no longer need its state, empty the bucket of every
object version (the S3 console's **Empty** action on the bucket does that), then delete
the bucket and the table:

```bash
aws s3api delete-bucket --bucket idp-tf-<stack-name>-<account-id>-<region>
aws dynamodb delete-table --table-name idp-tf-lock-<stack-name>
```

Emptying it from the command line means deleting each version by its `VersionId`;
`aws s3 rm --recursive` removes only the current versions and leaves the bucket
undeletable. `delete-objects` takes at most 1000 keys per request and refuses an empty
list, so loop over `list-object-versions` pages if you script it.

## Parameters

Each CloudFormation parameter of the main template is a variable of the root module,
named in snake_case: `AdminEmail` is `admin_email`, `MaxConcurrentWorkflows` is
`max_concurrent_workflows`, `PermissionsBoundaryArn` is `permissions_boundary_arn`.
A run of capitals is one word, so `WAFAllowedIPv4Ranges` is
`waf_allowed_ipv4_ranges`, `ExternalIdPOIDCClientId` is `external_idp_oidc_client_id`
and `CloudFrontPriceClass` is `cloudfront_price_class`. The module's `variables.tf`, and
the `parameters` map in its `idp-terraform.json`, give every exact name. A `CommaDelimitedList` parameter
is a `list(string)` variable, so `LambdaSubnetIds` is written
`lambda_subnet_ids = ["subnet-a", "subnet-b"]`. A `NoEcho` parameter is a `sensitive`
variable.

Each variable carries the CloudFormation parameter's description and default, and its
constraints as Terraform `validation` blocks: allowed values, allowed pattern, minimum
and maximum value, with the parameter's constraint description in the error message.
A value CloudFormation would refuse is therefore refused at `terraform plan`, before
anything is changed.

`stack_name` is the name of the deployment. It plays the role of the CloudFormation
stack name: it is the value of `AWS::StackName` everywhere in the templates, the
prefix of generated resource names, and the name of the label stack. It must start
with a letter, contain only letters, digits and hyphens, and be at most 25 characters,
the same limit the CloudFormation template enforces.

To change a setting, change the variable in your configuration (or in
`terraform.tfvars` in the `idp-cli` directory), then run `terraform plan` and
`terraform apply`. Do not change settings on the label stack: it does not deploy
anything, and its parameters refuse any other value, as the next section explains.

## The read-only label stack

Every Terraform deployment creates one small CloudFormation stack, named exactly like
the deployment (`stack_name`). It is a label, not a deployment: it manages no
resources, and Terraform is the only thing that writes to it. It exists for two
reasons. It lets you find and cross-reference Terraform deployments of the
accelerator, and their versions, from CloudFormation alongside CloudFormation
deployments. And it is how `idp-cli` and the SDK look up a Terraform deployment's
resources by `--stack-name`.

The label stack has:

- A description made of the main template's description, which carries the
  accelerator's tracking marker and version (for example
  `AWS GenAI IDP Accelerator (uksb-r8evguc4p9) (SO9027) (v<version>)`), then
  `(Terraform)`, then a notice that it is a read-only label updated only by Terraform.
  A search on the tracking marker finds both kinds of deployment; `(Terraform)` tells
  them apart.
- The tags `ManagedBy=Terraform`, `ReadOnly=true`, and a `Purpose` tag saying to update
  it only with `terraform apply`.
- One resource, an `AWS::CloudFormation::WaitConditionHandle`, which creates nothing
  and costs nothing. Its metadata records the version, that the deployment is
  managed by Terraform, and a hash of the parameters and outputs, so every apply that
  changes a setting or an output also updates the stack (CloudFormation performs no
  update when only parameter values or outputs change).
- The deployment's settings as parameters, under their CloudFormation names
  (`AdminEmail`, `LogLevel`, and so on), with the values Terraform applied, so the
  console's Parameters tab shows them as it would for a CloudFormation stack. Each
  description starts with `READ-ONLY`, and the console groups them under a read-only
  heading. They are read-only by construction, not only by convention: each
  parameter's allowed values are exactly its current value, so a CloudFormation update
  that tries another value is refused, with a message saying to change it in
  Terraform. `NoEcho` parameters are left out.
- The main template's outputs, plus `TerraformResourceDirectory`, which names an S3
  object listing every resource of the deployment in CloudFormation's shape (logical
  ID, type and physical ID, per module), and `TerraformResourceDirectoryVersion`, a
  hash of that object's content.

The variable `enable_cfn_stack_label` controls the label. It defaults to `true`. Set
it to `false` to skip the stack, for example where the deploying role may not use
CloudFormation. With `idp-cli deploy --terraform`, pass `--terraform-no-label`, which
writes `enable_cfn_stack_label = false` into `main.tf`; a later deploy from the same
directory keeps it off unless you pass `--terraform-label`. Without the label,
`idp-cli` and the SDK find the deployment through the values it publishes in
Parameter Store instead (with the Feature Platform enabled, the default), which serves the commands that work on documents and,
from contract revision 3, the configuration, Test Studio, chat, attributes and
tenancy commands; `deploy`, `delete`, `upgrade`, `tenancy deploy-policies` and the
MCP commands still need the label (see
[Using `idp-cli` and the SDK](#using-idp-cli-and-the-sdk)).

## What still uses CloudFormation

A Terraform deployment does not deploy through CloudFormation, and it does not use
the Cloud Control API, whose actions are also in the `cloudformation:` IAM namespace.
Two optional things use CloudFormation's API:

- **The label stack**, the module's one `aws_cloudformation_stack` resource, described
  in the previous section. It is created, updated and deleted with the credentials
  Terraform runs with, using the `cloudformation:` stack actions. Setting
  `enable_cfn_stack_label = false` removes it. `idp-cli` and the SDK still address
  the deployment by `--stack-name` for the commands that work on documents
  (`process`, `status`, `download-results` and the like), through the values the
  module publishes under `/idp/<stack name>/` in Parameter Store when the Feature
  Platform is enabled, which need
  `ssm:GetParameters` and no CloudFormation permission; the commands that read
  CloudFormation for anything else (`config-*`, `process --test-set`, Test Studio,
  `chat` and others) then cannot find it. See
  [How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment).
- **Feature-platform extensions installed as CloudFormation stacks** (see
  [Feature Platform](./feature-platform.md)). The module creates no CloudFormation
  exports. It does create the Parameter Store values extensions read,
  `/idp/<stack name>/<Name>` (the
  [host values](./feature-platform-developer-guide.md#2-implement-the-host-contract)),
  with the same names and values a CloudFormation deployment has, and
  `idp-feature-cli deploy` installs an extension of this release there as a stack
  with `HostValueSource=ssm`, which calls CloudFormation. `idp-feature-cli deploy
  --terraform` installs it as a Terraform module instead, with no CloudFormation
  call; see
  [Terraform hosts](./feature-platform-developer-guide.md#terraform-hosts---terraform).
  The deployment's web UI makes no CloudFormation call for an extension either: the
  module publishes `/idp/<stack name>/HostDeploymentTool = terraform`, and the
  extension pages show the Terraform configuration, the `terraform` commands and the
  equivalent `idp-feature-cli deploy --terraform` command, which you run yourself,
  instead of a CloudFormation console link; see
  [Extensions on a Terraform host](./feature-platform.md#extensions-on-a-terraform-host).
  The extension Terraform runner, an ECS Fargate task that applied the module from the
  web UI on a deployment with `EnableExtensionTerraformRunner=true`, was removed in
  0.7.1. Such a deployment keeps the runner's state bucket, and the extensions the
  runner installed are managed with `idp-feature-cli deploy --terraform
  --terraform-state runner`.
  Either way an extension that reads exports only is refused, which includes every
  extension of 0.6.18 or earlier. `EnableFeaturePlatform` set to `false` removes the
  platform.

The CloudFormation custom resources in the templates do not need CloudFormation: the
module's bridge function calls their handlers itself. Nor do the deployment's Lambda
functions at run time, which matters where a service control policy denies
`cloudformation:*` to every principal in the account, the functions' roles included:

- The handlers that read their own stack's status on CloudFormation (the image
  bootstrap, which also runs the customer-managed KMS key check, and every handler
  built on the custom-resource contract in `idp_common.cfn`) recognise the stack id
  the bridge sends, which ends in `/terraform`, and do not call CloudFormation for it.
- `DataMartRollupFunction`, which walks the stack tree on CloudFormation, and the MCP
  handler (`AgentCoreMCPHandlerFunction`), whose batch tools read the stack's resources
  through the IDP SDK, read the deployment's resource directory from S3 instead. That object is written whether or
  not the label stack exists, and near the end of the first apply, because it lists
  every resource; if the rollup's schedule runs it before then, the lookup answers as
  CloudFormation does for a stack that does not exist, and that run finds nothing to
  attribute, rather than calling CloudFormation. Inside a Terraform deployment the
  lookup never sends a call on to CloudFormation.
  The MCP handler's batch tools also check the deployment's own label stack with
  `DescribeStacks`, which goes to CloudFormation, so with the label off they refuse
  requests; the MCP `search` tool and the web UI are unaffected.

So the module can be deployed where a service control policy denies every
`cloudformation:` action, with the label off (`--terraform-no-label`, or
`enable_cfn_stack_label = false`). The feature platform (`EnableFeaturePlatform`,
which is `false` by default) can be on there too, with each extension installed by
`idp-feature-cli deploy --terraform` or by the Terraform configuration the web UI
generates:

```hcl
module "idp" {
  source                 = "<module zip URL>"
  stack_name             = "idp-tf"
  admin_email            = "admin@example.com"
  enable_cfn_stack_label = false
}
```
 The
deployment then has no `idp-cli` and SDK access by `--stack-name`, and its
extensions are Terraform modules rather than stacks.
`idp-cli deploy --terraform` itself still works there, and makes no CloudFormation
call either, once the label is off: for a new deployment given `--terraform-no-label`,
and for every later deploy from a directory whose `main.tf` records the label off. It
then reads no label, keeps the parameters an earlier deploy set from the directory's
`idp-cli-parameters.json`, and reports no outputs.

⚠️ **A new deployment with the label off is not checked for a CloudFormation stack of
the same name.** With the label on, `idp-cli deploy --terraform` refuses a name an
ordinary CloudFormation stack already uses, because the label stack would take that
name. That check is a `cloudformation:DescribeStacks` call, which is exactly what an
account denying CloudFormation refuses, so with the label off it is not made. The
module's resources are named after the deployment, so pick a name no CloudFormation
deployment of the accelerator in the account and Region uses.

Turning the label off on a deployment that has one (`--terraform-no-label` on a
directory whose label is on) reads the label once more before the apply, because the
label is where the deployment's parameters in effect are recorded; the apply then
deletes the label stack. Do that while the deploying credentials may still call
CloudFormation. `idp-cli delete --terraform` makes no CloudFormation call with the
label on or off. With the label on, a caller refused `cloudformation:DescribeStacks`
still gets a deploy: the refused read is treated as no label, so the parameters come
from the directory and no outputs are reported. The first upgrade
from a module that used `awscc` is the one exception: it destroys the earlier Lambda
layer versions, and any resource that module had and the new one does not, through
`awscc`, which needs Cloud Control for that one apply. Such a deployment had Cloud
Control access when it created them.

What has been measured: the standard module deployed from a root configuration like
the one above through a role that is administrator apart from an explicit deny on
`cloudformation:*`. Every resource was created on the first apply, the plan after it
was empty, a document was processed, and CloudTrail recorded no CloudFormation or
Cloud Control call by the deploying role or by any of the deployment's roles. That
deny covered the deploying role only; a service control policy also covers the
deployment's own roles, which the CloudTrail check stands in for. With the feature
platform on (measured on a 0.7.0 development build, December 2026), the sample
extension was installed, re-planned (empty), updated and uninstalled with
`idp-feature-cli deploy --terraform` under the same deny, and CloudTrail recorded no
CloudFormation or Cloud Control call by any of those sessions or by the roles the
installs created.

### How this is verified

Two tests hold this section to the module. Offline, on every pull request,
`test_nothing_but_the_switchable_label_needs_cloudformation` in
`terraform/translator/tests/test_offline_templates.py` checks that the generated
module creates nothing through CloudFormation's API apart from the label stack, and
that the label switch removes it. Live, `make stacktest-terraform-no-cloudformation
MODULE_URL=<module zip URL>` deploys the module with `idp-cli deploy --terraform
--terraform-no-label`, using credentials whose session policy denies
`cloudformation:*`. It first checks that the deploying role may call CloudFormation
without that policy and is refused CloudFormation and Cloud Control calls with it.
It then checks that a plan straight after the apply is empty, that no label stack
exists, and that a document is processed to completion. The deployment has the feature
platform on and keeps the extension Terraform runner's state location
(`EnableFeaturePlatform=true`, `EnableExtensionTerraformRunner=true`), and under the
same deny the test installs the sample extension with `idp-feature-cli deploy
--terraform` and a local state, re-plans it (the plan must be empty), updates it by
deploying it again with a changed `LogLevel`, and uninstalls it. It then checks that
the two runner operations of the web UI's API, `startExtensionTerraformRun` and
`getExtensionTerraformRun`, are refused with the message that the runner was removed
in 0.7.1, and that the deployment's state holds none of the runner's resources and
still holds its state bucket; then it installs and uninstalls the extension with
`idp-feature-cli deploy --terraform --terraform-state runner`, checking the state
object in that bucket after each. Last, it fails if CloudTrail recorded any
CloudFormation or Cloud Control call by any of those sessions or by one of the
deployment's roles, whether the call was refused or not. The roles an extension
install creates are named after the deployment, so they fall under that rule, and
the test checks the names of the roles the local-state install created. Only the
probe's own calls are expected, and the check waits until CloudTrail has delivered
those for both services.

Given the headless module's URL (`idp-terraform-headless-<version>.zip`), the same
test deploys that module under the same deny, re-plans it, checks that no label
stack exists, processes the document and reads CloudTrail, then tears it down. It leaves out the
extension phases, because the headless module has no web UI, Cognito or
feature platform to install an extension through, and the run of `idp-cli` by stack
name, because the Parameter Store host contract it resolves the deployment through is
published by the feature platform's stack. Release validation runs it against
each release's headless module.

What the standard module's run covers is the deploy, the re-plan, the processing of one
document and the sample extension's lifecycle with a local state and with the
runner's state, with the functions
those paths run. It does not exercise every function the deployment has: the agents,
evaluation and reporting, the other features and the extension's own page are not
driven, so a call one of them makes only when used is not seen. The update changes a
parameter of the published version, not one version for another. The
deny is on the deploying identity, not a service control policy over the account, so
the deployment's own roles are covered by the CloudTrail check alone. The live test is wired into GitLab CI as a weekly schedule
(`IDP_RUN_TERRAFORM_NO_CLOUDFORMATION=true`) that runs it while the schedule is active in the GitLab
project, with its host in the pipeline's test VPC; see [Testing](./testing.md) for what each tier covers.

## Using `idp-cli` and the SDK

Pass the deployment name as `--stack-name`, exactly as for a CloudFormation stack:

```bash
idp-cli process --stack-name idp-tf --dir ./samples/
idp-cli config-download --stack-name idp-tf --output config.yaml
```

The commands that work on documents (`process`, `status`, `download-results` and
the like) read the deployment's buckets, queue, tables, state machine and lookup
function from Parameter Store, under `/idp/<stack name>/`, where the module
publishes them as a CloudFormation deployment does when the Feature Platform is
enabled (`EnableFeaturePlatform`, the default). That needs
`ssm:GetParameters` and no CloudFormation permission, and works with the label off;
see [How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment).

The commands that look a resource up by its logical ID, such as `config-download`
and `process --test-set`, read it from the same Parameter Store contract when the
host publishes it (contract revision 3), and otherwise use the label stack. This works because the [IDP SDK](./idp-sdk.md), which `idp-cli` is built on, installs
a hook on the CloudFormation clients it creates when `idp_sdk` is imported. For a
label stack, the hook answers the resource lookups (`ListStackResources`,
`DescribeStackResource`, `DescribeStackResources`, and `DescribeStacks` for nested
stacks) from the resource directory the label points at. Every other call, and every
call about a CloudFormation stack, goes to CloudFormation unchanged. Your own Python
code that uses `boto3` in the same process as `idp_sdk` gets the same behaviour.

`idp-cli deploy` and `idp-cli delete` without `--terraform` refuse a Terraform
deployment. A CloudFormation update or delete would act on the label stack, not on
the deployment, so the CLI stops and names the Terraform command to run instead.

## Deleting

To delete a deployment made with `idp-cli`, run:

```bash
idp-cli delete --terraform --stack-name idp-tf
```

Add `--terraform-dir DIR` if you deployed with a directory other than the default, and
`--force` to skip the confirmation. The delete runs against the deployment directory's
`.idp-module/`, the module `main.tf` names as its `source`, so that directory has to
be there: a delete refuses, before running anything, a directory whose `.idp-module/`
is missing or is not the module `main.tf` records. Copy the deployment directory with
its dotfiles. A deployment applied with
`--terraform-assume-role-arn` keeps that role in `main.tf`, so the delete uses it
too; pass `--terraform-assume-role-arn` to the delete to set or change it, which
rewrites the two provider blocks before `init`. The command empties the deployment's buckets the
way the CloudFormation delete path does, except the module's custom-resource bridge
buckets (`cfn_bridge`, created with `force_destroy`): those hold the physical ID of each
custom resource, which the resource's delete needs, and `terraform destroy` empties
them itself after the custom resources are deleted. It then removes from Terraform state every
resource whose CloudFormation `DeletionPolicy` keeps it (`Retain` or
`RetainExceptOnCreate`), and then runs `terraform destroy`. Before emptying the
buckets it stops any running Glue crawler in the state, waiting up to ten minutes,
because a running crawler cannot be destroyed, and disables the knowledge base's
ingestion schedules and stops any running ingestion job, waiting up to 15 minutes,
because Bedrock refuses to delete a data source while a job runs (see [Knowledge base
ingestion](./idp-cli.md#delete)). Like the bucket emptying, those run with the command's own credentials, not the role
`--terraform-assume-role-arn` names for the providers, so those credentials need the
permissions listed there. Removing a resource from
state means Terraform forgets it without deleting it, so the resources CloudFormation
would retain are retained here too: the logging bucket, the data buckets, the KMS key
that encrypts them, and the other resources the templates mark that way. A resource
the templates retain only for an update that removes it is destroyed: the two
Knowledge Base roles, which `idp-cli delete` also removes from a CloudFormation
deployment (see [The Knowledge Base roles](./idp-cli.md#the-knowledge-base-roles)). The command
reports which retained resources were left, as the CloudFormation path does, naming the
Region-wide API Gateway account setting and the KMS key for what they are rather than
by their identifiers. For the key it also prints the `aws kms schedule-key-deletion`
command to run once none of the retained data is needed; the key costs about $1 a
month until then. See [The retained KMS key](./idp-cli.md#the-retained-kms-key).

It also lists the log groups AWS services created on the deployment's behalf, which
neither `terraform destroy` nor a CloudFormation stack delete removes, because neither
created them: the `/aws/lambda/<function>` group of each function that logs to Lambda's
default group, the `/aws/codebuild/<project>` group of a
build project that logs to CodeBuild's default, and the Glue crawler's log streams.
Each group exists only if its resource ran, and the service creates it with no
retention. The crawler writes to `/aws-glue/crawlers`, which every crawler in the
Region shares, so delete only the streams named after this deployment's crawler, not
the group.

Every function of this release's module logs to a group the module declares, so on
a new deployment that list holds no Lambda group. A deployment first applied from an
earlier release, whose custom-resource handlers logged to Lambda's default group,
still has those `/aws/lambda/<function>` groups, and the list does not show them,
because it is derived from each function's current logging configuration. Every
function name starts with the `stack_name` you deployed with, and the groups the
module declares are gone after the destroy, so this lists what is left:

```bash
aws logs describe-log-groups --log-group-name-prefix "/aws/lambda/<stack_name>-" \
    --query "logGroups[].logGroupName" --output text
```

The Terraform delete does not remove the Amazon Textract Insights or Bedrock Data
Automation projects and blueprints that the blueprint sync created for a
Blueprint-mode profile; on a CloudFormation deployment,
`idp-cli delete --wait` does (see [`delete`](./idp-cli.md#delete)), and a stack
delete made any other way does not. They are named `<stack_name>-<version>` (projects)
and `<stack_name>-<class>-<hash>` (blueprints). Delete a project before the blueprints
it uses, and each blueprint's versions before the blueprint. Check that a name is not
another deployment's whose `stack_name` begins with yours.

If you deployed with your own root configuration, do the same steps yourself. The
module's `idp-terraform.json` lists the retained resources in `retainedAddresses`,
relative to the module and without instance keys. After `terraform init` the module is
normally extracted under `.terraform/modules/idp/`. The following commands collect
every instance of those resources in state into `remove.txt`, then remove them all
with one `terraform state rm`, as `idp-cli` does; each call reads and writes the
whole state, so one call per address is slow with a remote backend. They do
what `idp-cli` does, and select the same addresses as `idp-cli` from a state list
built from the generated module, but have not themselves been run against a live
deployment, so read `remove.txt` before you run the last two commands.

```bash
jq -r '.retainedAddresses[]' .terraform/modules/idp/idp-terraform.json > retained.txt
terraform state list | while IFS= read -r addr; do
  bare=$(printf '%s' "$addr" | sed -E 's/\[[^]]*\]//g')
  if grep -qxF "${bare#module.idp.}" retained.txt; then
    printf '%s\n' "$addr"
  fi
done > remove.txt
# Read remove.txt, then:
addrs=(); while IFS= read -r a; do addrs+=("$a"); done < remove.txt
terraform state rm "${addrs[@]}"
```

Keep the logging bucket in that `terraform state rm` even when you mean to delete
everything, and delete it yourself after the destroy. Most of the deployment's other
buckets send their S3 server access logs to it, and S3 delivers those logs some time
after the requests, so the requests `terraform destroy` itself makes refill the
logging bucket while the destroy runs: emptying it first and letting `terraform
destroy` delete it fails with `BucketNotEmpty` (seen in two live teardowns on
2026-12-23). `idp-cli delete --terraform` retains the logging bucket in the same way,
so its destroy does not meet this.

Before `terraform destroy`, empty every bucket it will delete that holds objects, or
its deletion fails. The module's own custom-resource bridge buckets (`cfn_bridge`)
are created with `force_destroy` and need nothing. Run after the `terraform state rm`
above, this lists the module's other buckets still in state, such as the Jobs API
staging bucket when `EnableJobsApi` is `true`:

```bash
terraform state list | grep -E '^module\.idp\..*(aws|awscc)_s3_bucket\.' \
  | grep -v '\.cfn_bridge$'
```

Leave the bridge buckets alone even if they hold objects: each custom resource's
physical ID is recorded there, and the custom-resource bridge refuses to delete a
custom resource whose record is missing, failing the destroy with a message naming
the resource and the missing record. That refusal is part of the bridge the
deployment applied, so a deployment applied from a module released before it instead
deletes the resource with an invented ID and ignores a failure; apply the current
module first, or keep the bridge buckets intact, to avoid leaving resources behind. If that happens, either put the record back
(`state/<stack_name>/<LogicalId>.json` in that module's bridge bucket, holding
`{"PhysicalResourceId": "<id>"}`) and run `terraform destroy` again, or delete the
resource yourself and `terraform state rm` its `aws_lambda_invocation` first.

Buckets of your own in the same root configuration need the same treatment. Then run
`terraform destroy`. Retained resources keep running up costs (storage, mostly) until
you delete them yourself.

To delete the logging bucket once the destroy has finished and nothing writes to it
any more: it is versioned, so empty it of every object version (the S3 console's
**Empty** action does that), then delete it:

```bash
aws s3api delete-bucket --region us-west-2 --bucket <logging bucket name>
```

If that also fails with `BucketNotEmpty`, logs for the last requests were still being
delivered; empty it again and repeat.

### Deleting a deployment whose functions are in a VPC

With `DeployInVPC` set to `true`, or with a private API whose functions use
`LambdaSubnetIds`, a destroy takes about 25 minutes longer: it deletes the root
module's functions, waits 25 minutes, and only then deletes their execution roles.

Lambda gives the functions on the same subnets and security groups one shared
network interface per subnet, and deletes it some time after the last of those
functions is gone, up to 20 minutes later according to the Lambda Developer Guide.
It deletes it with the permissions of the role of the function that created the
interface, the one its description names (`AWS Lambda VPC ENI-<function>`). If that
role is deleted first, the interface is left behind as an orphaned interface: type
`interface`, status `available`. It keeps an address in the subnet and keeps the
subnet and the security group from being deleted, and nothing removes it. In a
destroy of the standard module with `DeployInVPC` (December 2026), Lambda started
deleting the two interfaces 19 minutes after the last function was deleted, which
is why the wait is 25 minutes rather than 20. In a test with two functions sharing an
interface, deleting the creating function's role first left the interface orphaned,
and deleting only the other function's role did not.

The wait is a `time_sleep` named `lambda_eni_release` in the root module: every root
function with a `vpc_config`, the custom-resource bridge included, depends on it,
and it depends on those functions' roles, their managed-policy attachments and the
inline policies that allow `ec2:DeleteNetworkInterface`. When no function is in a
VPC it is `0s` and costs nothing, and switching `DeployInVPC` updates it in place.
The wait is in the module, so a destroy from your own root configuration gets it as
well. While it sleeps it holds one of Terraform's `-parallelism` slots. If a destroy
is interrupted during the wait, run it again: the roles are still in state, and the
second destroy waits again before deleting them.

The nested modules have no wait. Everything in a nested module is destroyed before
the root module's resources it depends on, so its roles are gone before the root's
functions whichever way it is arranged, and the interfaces they share are released
only after those, with the role of the root function that created them. In the
standard module that is the image bootstrap function, the first function the module
creates. One case is not covered: a nested module's function that creates an
interface the root's functions also use, which can happen when the root and a nested
module first use the same `EgressSubnetIds` at the same time. Such an interface is
orphaned at the destroy, and is removed as described below.

A deployment last applied with a module released before 0.7.1 has no wait, and its
destroy runs with the module the deployment directory holds. Apply the current
release first, or after the destroy delete what was left: list the deployment's
subnets' orphaned interfaces with

```bash
aws ec2 describe-network-interfaces \
  --filters Name=subnet-id,Values=<subnet-1>,<subnet-2> Name=status,Values=available \
    "Name=description,Values=AWS Lambda VPC ENI-<stack_name>-*" \
  --query "NetworkInterfaces[?InterfaceType=='interface'].[NetworkInterfaceId,Description]" \
  --output text
```

and delete each with `aws ec2 delete-network-interface --network-interface-id <id>`
once at least 25 minutes have passed since the destroy and the function its
description names no longer exists (`aws lambda get-function --function-name <name>`
answers `ResourceNotFoundException`). An interface Lambda is still releasing has the
same type and status for a short time, which is why the wait matters.

A deployment migrated in place from `genai-idp-terraform` with a private network that
keeps the old deployment's subnets and security group, as the migration guide's
procedure does, uses interfaces that upstream's functions created. They carry
upstream's function names, so the stack-name filter above does not find them; see
[Network interfaces the new deployment shares with the old
one](./terraform-migration.md#network-interfaces-the-new-deployment-shares-with-the-old-one).

## Upgrading

To upgrade, point the module at the new release's URL and apply:

1. Change `source` in the `module "idp"` block to the new version's zip URL.
2. Run `terraform init`, which downloads the new module. Terraform refuses to plan
   with a changed module source until you do.
3. Once only, when the deployment still holds `awscc` resources (`terraform state
   list | grep awscc_` lists any), run `idp-cli terraform adopt-awscc --module
   .terraform/modules/idp ...` as
   [Upgrading from a module that used awscc](#upgrading-from-a-module-that-used-awscc)
   describes, so the plan imports those resources instead of recreating them.
   If you skip this step, the module does not destroy the resources it adopts: it
   forgets each one (`will no longer be managed by Terraform, but will not be
   destroyed`) and the plan creates a new resource for it, which fails on a name
   already in use or duplicates the resource. The `awscc` resources the module does
   not adopt, listed under
   [Upgrading from a module that used awscc](#upgrading-from-a-module-that-used-awscc)
   (the Lambda layer versions, earlier API Gateway deployments, and resources the
   new release no longer has), still plan as destroys, so the plan also needs your
   `awscc` provider block. Do not apply such a plan: run `adopt-awscc` and plan
   again.
4. Run `terraform plan` and read it. Replacements of stateful resources (buckets,
   tables, the user pool, keys, the knowledge base) deserve a close look before you
   apply; `jq -r '.statefulAddresses[]'
   .terraform/modules/idp/idp-terraform.json` lists them.
5. Run `terraform apply`.

The label stack's description and metadata move to the new version in the same apply.
With `idp-cli`, run `idp-cli deploy --terraform` again with the same `--stack-name`
and `--terraform-dir`, and the new `--terraform-module-url` (or none, for the latest).
You do not need to repeat the `--parameters` you passed before: as a CloudFormation
update does, the upgrade keeps the value the deployment has for every parameter you
do not pass, whether you set it or it took the default, and applies the parameters
you pass now over them. A parameter that is new in the release takes its default.

The values come from the deployment's [label stack](#the-read-only-label-stack),
whose parameters Terraform writes at every apply with each parameter's value in
effect. The label stack lives with the deployment rather than in your directory, so
a second operator who deploys from another directory against the same state backend
gets the deployment's current settings rather than the module's defaults. It is
also what lets a deployment made with an earlier `idp-cli`, which recorded only the
values that were passed, keep its defaulted values on its first upgrade: in
particular, release 0.6.15 changed the default of `EnableMCP` from `true` to
`false`, and a deployment that never passed it keeps `EnableMCP=true`. The label
stack leaves `NoEcho` parameters out, so their values come only from the directory's
`idp-cli-parameters.json`; a second operator must pass any that the deployment set.
If the label stack and the directory disagree (another operator changed a setting
since), the label stack's value is used, because it is the value last applied.

After each apply, `idp-cli-parameters.json` records every parameter's value in
effect, defaulted ones included, so a later upgrade from that directory keeps them
even where the label stack cannot be read, and where it is already off, when idp-cli
reads no label at all. Before the plan, the output lists the
values the upgrade kept that differ from the new module's defaults, and the new
parameters that took their defaults. A parameter no longer in the new module is
dropped with a message.

⚠️ Without a label stack (`enable_cfn_stack_label = false`), a deployment whose directory has only the passed
values, as an earlier `idp-cli` wrote it, falls back to those: every parameter never
passed takes the new module's default. The deploy then prints a warning naming each
such parameter whose default differs between the installed module and the new one,
so you can pass the old value with `--parameters`. A second operator in a fresh
directory without the label stack gets the module's defaults with no warning,
because nothing distinguishes that from a first deploy; pass every setting the
deployment has.

Your own root configuration does not get this: a variable you do not set takes the
new module's default, so read the release's `CHANGELOG.md` for changed defaults
before upgrading it. The `idp-cli` deploy runs `init -upgrade` because the module
changed, and refuses the plan if it would delete or replace a stateful
or retained resource (see
[With `idp-cli deploy --terraform`](#with-idp-cli-deploy---terraform)).

### Checking an upgrade before it runs

`idp-cli upgrade check` reads a CloudFormation stack and a change set, so pointed at a
Terraform deployment's label stack alone it would check nothing; it refuses that
instead, naming the command to run. Give it the deployment's directory:

```bash
idp-cli upgrade check --stack-name idp-tf \
  --terraform-dir ./idp-terraform/idp-tf \
  --terraform-module-url <the new module's zip URL>
```

Without `--terraform-module-url` (or `--terraform-module-version`) it checks the
latest published module for the Region. It runs `idp-cli deploy --terraform
--terraform-plan-only`, which does everything a deploy does up to the apply: it
stages the new module, adopts `awscc` resources, rewrites recorded dependencies if the
plan reports a cycle, and runs every check of the saved plan (resources that hold data
or that CloudFormation retains, the adoption, the host values installed extensions
read). Then it writes the plan as text to `idp-cli-plan.txt` in the directory, readable
by you only, prints how many resources it would create, update, replace, delete,
import and forget, and stops. It exits 1 when the deploy would refuse the plan, naming
why, and prints `Nothing refuses this update` otherwise.

Nothing is applied. The state changes the plan needed (the adoption, a dependency
rewrite) are undone: the state is pushed back as it was, at a higher serial, and the
adoption files are put back. A local state is not moved into S3. The directory is left
configured for the new module, as after a refused deploy, and the deploy you run next
plans again from the start, so the plan file is for reading, not for `terraform
apply`. Read it before you upgrade: replacements of the resources the check guards
are refused anyway, but every other replacement, and each in-place update, is listed
there.

`idp-cli-plan.txt` stays in the directory until you delete it; a later plan-only run
overwrites it, and a deploy leaves it alone. It names every resource the plan touches
and the attribute values the plan shows for them (bucket and role names, ARNs,
configuration values; Terraform prints a sensitive value only as `(sensitive value)`),
so delete it once you have read it and do not commit or share it. idp-cli writes no
`.gitignore`: if you keep the deployment directory under version control, exclude
`idp-cli-plan.txt`, `terraform.tfstate*` and `.terraform/` yourself.

A plan-only run creates no AWS resources and changes no setting of the state backend.
When the directory's state is in S3, it plans against the state bucket and lock table
where they are and leaves any protective setting the bucket lacks for the next deploy
to add. It does write the state object: a dependency rewrite the plan needed, and the
restore that undoes it, are each pushed at a higher serial, so do not run it while an
apply of the same deployment is running elsewhere. When
either does not exist yet, as for a new directory or a mistyped `--terraform-dir`, it
refuses before writing anything to the directory, because there is no state in S3 to
plan against. To plan a new deployment without creating its state backend, run
`idp-cli deploy --terraform --terraform-plan-only --terraform-state local` in a
directory you will not deploy from: a directory planned that way keeps a local state on
its next deploy, as any directory a deploy has used keeps its backend.

### What an upgrade does to the module's secret values

No secret value changes on an upgrade, so the MCP callers and the external identity
provider keep working without being reconfigured:

- The MCP caller signing secret keeps the value it has. The first plan after the
  upgrade creates `random_password.mcp_caller_signing_secret_value`, shown only as
  `(sensitive value)`, and no change to the secret's version: the module ignores
  `secret_string` after the secret is created, so the generated value is never
  written over the existing one. A deployment that adopts its secret from an `awscc`
  module writes it as a version without the `AWSCURRENT` label, which leaves the
  value in use in place (see
  [Upgrading from a module that used awscc](#upgrading-from-a-module-that-used-awscc)).
- The external OIDC client secret is read from Secrets Manager by the module itself
  from then on, so the deploying credentials need the `secretsmanager:GetSecretValue`
  grant described under [Prerequisites](#prerequisites). Its value is the one the
  identity provider already holds. When the plan cannot read it before the apply,
  as on the upgrade from a release whose custom resource was `ResolveOIDCClientSecret`,
  the plan shows the provider's `provider_details` as an in-place update with
  `(sensitive value)`, and the apply writes the same value.
- `terraform init` installs the `hashicorp/random` provider. If you install
  providers from a mirror, add it there first.

### Upgrading to the release whose functions are container images

From this release every Lambda function of the module is a container image, and the
upgrade from an earlier module is an ordinary `terraform apply` of the new module (or
`idp-cli deploy --terraform` with the new module URL), with nothing to run before it,
except from 0.6.15 or 0.6.16.

⚠️ **From 0.6.15 or 0.6.16, use `idp-cli` 0.7.1 or later, or upgrade through 0.6.18.**
A Terraform deployment on either release cannot plan a direct upgrade with the 0.7.0
`idp-cli` or with a root configuration of your own that has had only the first
dependency rewrite, because Terraform reports a dependency cycle
([#2860](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2860)).
`idp-cli deploy --terraform` from 0.7.1 on upgrades it directly: its plan is refused
twice, and the deploy rewrites the recorded dependencies each time (see below). An
upgrade from 0.6.15 also crosses the inline-policy rename of 0.6.16, and its apply can
remove an inline policy it has just written
([#2861](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2861));
the deploy then applies the follow-up plan that creates it again. Run `idp-cli upgrade
check --terraform-dir <dir>` first to read the plan. For a root configuration of your
own, run `idp-cli terraform rewrite-dependencies --apply` and then, if the plan still
reports the cycle, `--clear-declared --apply`; after the apply, run `terraform plan`
and apply again if it creates an `aws_iam_role_policy`. With the 0.7.0 `idp-cli`, upgrade
in this order instead:

1. Upgrade to 0.6.18 with the 0.6.18 `idp-cli` and module.
2. Run `terraform plan`, and run the same 0.6.18 deploy again until the plan is
   empty. From 0.6.15, one extra run is needed to restore an inline policy the first
   apply removes.
3. Upgrade to 0.7.0 with the 0.7.0 `idp-cli` and module.

What has been measured on the direct path: a 0.6.15 and a 0.6.16 deployment, each made
with that release's `idp-cli deploy --terraform` and module with its state local, were
upgraded with one `idp-cli deploy --terraform` of a development build of 0.7.1 to a
module published from the same build, with Terraform 1.17.2. On both, `idp-cli upgrade
check --terraform-dir` first reported the plan after both rewrites and put the state
back with every resource unchanged. On both, the deploy's plan was refused after the
first rewrite and succeeded after the second, the apply completed, the plan after it
was empty, every inline policy the state records existed in IAM, every user pool, app
client, key, queue, table, Glue table, secret, parameter and topic kept its identity,
and a document was processed. The 0.6.15 upgrade's apply removed
`document_processing_state_machine_role_policy15`, the policy #2861 names, and the
deploy created it again with the follow-up plan. The one bucket that went is the
multi-document discovery stack's custom-resource bridge bucket, which this module no
longer has, as on an upgrade from 0.6.18. Two orders the second rewrite gives up (the
destroys of replaced old objects) cannot be seen in a plan; on these two deployments
nothing in the apply failed for them.

What the plan does, and why it is safe:

- **Every function is replaced.** Each function becomes an `arm64` image
  (`package_type = "Image"`) whose `image_uri` names the deployment's own image
  repository and the image's digest, so each `aws_lambda_function` of the earlier
  module is destroyed and a new one created. A function whose name the module
  generates gets a new name for it (the hash at its end changes), as CloudFormation
  gives a replaced function a new name, so the new function never collides with the
  one it replaces, and every permission, event source mapping and reference that
  names the function moves to the new one in the same apply. Most functions are
  created before the earlier one is destroyed; some are destroyed first, so for a
  short time during the apply they are absent, and documents that arrive then can
  fail. Upgrade while no documents are being processed. A function URL belongs to
  its function, so the chat stream's URL gets a new host name; the web UI deployer
  writes it into the UI's runtime configuration in the same apply. The two functions
  that are
  not images are the custom-resource bridge and the image bootstrap. The Lambda
  layer versions, the CodeBuild projects that built the web UI and the container
  images during deployment, their ECR repositories and the custom resources that
  ran those builds are destroyed and not replaced, because nothing is built at
  deployment any more.
- **The image bootstrap fills the repository first.** A new
  `aws_ecr_repository.image_repository` is created, and
  `aws_lambda_invocation.image_bootstrap` copies the release's images into it from
  the image layout published beside the module (`<prefix>/<version>/images/` in the
  artifact bucket), byte for byte, before any function that uses them is created.
  On a later upgrade it copies only what the repository does not already hold, and
  deletes the images
  that are in neither the new release nor the one before it, so a deployment
  holds two releases' images at most. The bootstrap is a zip function with inline
  code, because it cannot be an image from the repository it fills. Docker is not
  needed on the machine that runs Terraform.
- **The web UI is deployed by a custom resource.** `aws_lambda_invocation.web_ui_deployment`
  copies the UI bundle published with the release into the web UI bucket and writes
  the deployment's runtime configuration, `runtime-config.json`, next to it, where the earlier module
  built the UI in CodeBuild.
- **Custom resources whose function was replaced are forgotten, not destroyed.**
  Their logical ids gain a `G2` suffix in this release, and the module carries a
  `removed` block with `lifecycle { destroy = false }` for each old one (see
  [What keeps an upgrade from replacing a resource](#what-keeps-an-upgrade-from-replacing-a-resource)),
  so Terraform drops the old invocation from the state without sending the earlier
  release's handler its Delete, and creates the renamed one, which adopts what the
  old one managed. Several of those old Deletes are destructive (one empties the test
  set bucket, one revokes every MCP credential), so do not remove these blocks. The
  plan lists them as `forget`, and `idp-cli deploy --terraform` refuses a plan that
  would delete one. This is why the module needs OpenTofu 1.10 or later.
- **The upgrade neutraliser is not in the module.** The CloudFormation template's
  upgrade neutraliser (`UpgradeNeutraliser`, with its function and log group) is the
  custom resource that stops the same old Deletes during a stack update. Terraform
  sends none, so the translation leaves the three resources out.

With `DeployInVPC=true` the image bootstrap and the web UI deployer run in the
VPC's private subnets, like the other functions, and need the same endpoints (or a
NAT route); the list is in [VPC secured mode](./vpc-secured-mode.md). Under Terraform the bootstrap makes no
CloudFormation call: the stack id the bridge sends names no stack, and the bootstrap
recognises it, so the CloudFormation endpoint is not needed for it and a service
control policy that denies every `cloudformation:` action does not stop it.

Two resources keep a create-only setting across this upgrade where a plain
translation would replace them:

- The Cognito user pool's domain takes its value from the renamed `GetDomainG2`
  custom resource, whose result Terraform does not know at plan. Replacing the
  domain would delete it before `GetDomainG2` runs, and `GetDomainG2` would then find
  the pool without a domain and choose a new prefix, changing the hosted-UI and token
  URLs that identity providers and MCP clients use. The module keeps the domain the
  deployment has (`ignore_changes`), which is the value `GetDomainG2` returns for a
  pool that already has one. A new user pool still gets a new domain.
- A managed IAM policy whose description a release changes. The description forces
  a new policy, and the module keeps a policy's name for its life, so the new policy
  could only be created under the name the old one holds. The module keeps the
  deployed policy's description, and still updates its statements.

⚠️ **A deployment with `EnableWorkflows=true` has one more step.** This release no
longer has the DMN engine's artifact bucket (`aws_s3_bucket.engine_artifact_bucket`),
which held only the engine package the earlier release built, so the plan deletes
it. The earlier release listed the bucket in `statefulAddresses`, so
`idp-cli deploy --terraform` refuses that plan and names it. Check that it is the only
address the refusal names, and run the same deploy again with
`--terraform-allow-replace-stateful`. The bucket is not created with
`force_destroy`, so if the apply stops with `BucketNotEmpty`, empty that bucket and
apply again. Until an apply succeeds, `idp-cli deploy --terraform` keeps the earlier
module's protected addresses in `.idp-cli-previous-manifest.json` in the deployment
directory, so running the deploy again without the flag is refused the same way; the
deploy installs the new module before it plans, and without that record a second run
read the new module as the installed one and planned the bucket's deletion
unrefused. The next successful `idp-cli deploy --terraform` removes the file; if you
finish the upgrade with `terraform apply` instead, delete it yourself. Measured on a 0.6.17 deployment with `EnableWorkflows=true` upgraded with
Terraform 1.17.1: the bucket was deleted without `BucketNotEmpty`, and the workflows
stack's tables kept their data. A fresh 0.6.18 deployment with `EnableWorkflows=true`
cannot be made any more, because the 0.6.18 DMN engine build resolves mismatched
Jackson libraries and its tests fail, so this was measured from 0.6.17.

**An upgrade from a release before 0.6.18 also has its recorded dependencies
rewritten.** Terraform records each resource's dependencies in the state as the
configuration had them when it was last written, and orders a plan's deletes by those
records. On the upgrade of a 0.6.17 deployment the records tied resources the plan
updates to resources it deletes or forgets that the replaced functions also depended
on (the role sleeps 0.6.18 renamed, the DMN engine's build log group, the forgotten
custom resources), and the plan was refused with `Error: Cycle`. A 0.6.18 deployment
upgraded with Terraform 1.17.1 was refused the same way. When an update's plan is
refused with `Error: Cycle`, `idp-cli deploy --terraform` now removes two kinds of
record, pushes the state back, logs how many it removed and plans again: a kept
resource's records of resources the module no longer declares, and the records a
removed resource whose removal does nothing (a `time_sleep`, a `terraform_data`, or a
resource a `removed` block forgets) holds of kept resources. Every other removed
resource keeps its records. Three orders are given up for that plan, which is why
the rewrite waits for Terraform to refuse it: a removal that does nothing is no longer
ordered against the kept resources it depended on; a kept resource the plan replaces
no longer has its old object destroyed before the removed resources it depended on;
and a kept resource the plan updates in place no longer waits for their delete. A plan without a cycle is applied with the state's records unchanged.

A state written by 0.6.15 or 0.6.16 still cycles after that rewrite
([#2860](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2860)):
its records tie resources the new module still declares to each other in the layouts
later releases changed (inline policy names in 0.6.16, nested-stack moves in 0.6.17,
index-keyed policy attachments and the IAM wait resources in 0.6.18), and the loop
closes through the create-before-destroy replacements of the functions and the wait
resources. When the plan is refused again, `idp-cli deploy --terraform` makes a second
rewrite: every recorded dependency of each resource the module still declares, or
that a `moved` block moves, is removed, and the plan is made once more. Those
resources are then ordered by the configuration alone, as in a deployment created
from this module; the one order given up is that of the destroys of replaced old
objects, which their old records gave them. Removed resources keep their records, so
their deletes still come before the destroy of what they depended on. Each rewrite
the deploy made is printed after it. If the deploy stops before its apply, the state
is put back as it was.

A root configuration of your own gets the same rewrites on request: if its plan
reports `Error: Cycle` on such an upgrade, run
`idp-cli terraform rewrite-dependencies --terraform-dir <your root directory>` to see
how many records it would remove, add `--apply` to back up the state (under
`~/.idp-cli/terraform-backups/`, outside the root directory; delete the backup once the
upgrade has applied) and push the rewritten one, and plan again. If the plan still
reports the cycle, run it once more with `--clear-declared --apply`, which is the
second rewrite, and plan again. It reads the module where `terraform init` installed
it, so run it after `terraform init`, and after `adopt-awscc --apply` when the
deployment held `awscc` resources: it refuses a state that still holds resources the
module adopts. Only recorded dependencies change, and the next apply records them
again from the configuration.

What has been measured: a 0.6.18 deployment made with `idp-cli deploy --terraform`
from the published 0.6.18 module, with MCP and the knowledge base on, holding seeded
documents, two users, an edited configuration profile, a test set, an evaluation
baseline, an MCP credential and an ingested knowledge base, was upgraded with one
`idp-cli deploy --terraform` to a module published from a development build of this
release, with Terraform 1.7.5. The apply completed in one run; the plan after it was
empty; every bucket, table, user pool and key kept its identity and its data, both
users signed in with their earlier passwords, the MCP credential still issued tokens,
the knowledge base kept its id and every vector, the Cognito domain kept its prefix,
and a new document was processed. No earlier custom-resource handler that the release
renames received an event: the bridge sent none for an old logical id, the handlers
logged none, and Lambda recorded no invocation of those functions during the upgrade.
The five custom resources the release removes (the web UI and image builds, the image
repository cleanup and the stack-name check) received their Delete, which is what a
CloudFormation update sends them too. The upgraded deployment was then destroyed with
`idp-cli delete --terraform`, leaving nothing behind. The same upgrade, with the same
checks, passed with OpenTofu 1.10.10 and 1.13.9, and with Terraform 1.7.5 on a
deployment made with `DeployInVPC=true` in a VPC with the endpoints
`scripts/create_vpc_endpoints.sh` creates and a supplied customer managed key
(`CustomerManagedKmsKeyArn`), whose tables and buckets stayed on that key.

A root configuration of your own has been run through the same upgrade (measured
2026-12-23 on the 0.7.1.dev1 development build, Terraform 1.17.2, state in an S3
backend). A 0.6.18 deployment made from the root configuration in
[Your own root configuration](#your-own-root-configuration) with the published 0.6.18
module was upgraded by the documented steps: `terraform init` on the new module,
`idp-cli terraform adopt-awscc --apply`, `idp-cli terraform rewrite-dependencies
--apply`, `terraform plan` and `terraform apply`. The plan was 100 to import, 559 to
add, 208 to change and 345 to destroy, with no `Error: Cycle`; it applied in one run,
and the plan after it was empty. Every resource the upgrade adopted kept its physical
id; the one bucket destroyed is the custom-resource bridge bucket of the multi-document
discovery stack, which the new module does not declare. A new document was processed.
A second deployment made the same way and planned without `adopt-awscc` shows what
skipping the adoption does: the plan forgets the 96 resources the adoption would have
kept in state, still plans the destroy of the three Lambda layer versions and an API
Gateway deployment, and is refused with `Error: Cycle`, and `rewrite-dependencies`
refuses that state, naming the `adopt-awscc` command to run first. Run with the
adoption, that deployment upgraded like the first. Upgrades of a 0.6.18 deployment that
`idp-cli deploy --terraform` made, with the state in an S3 backend of its owner's and
in a `backend "local"` with a `path` of its own, each completed with one
`idp-cli deploy --terraform`, with the same checks.

### Upgrading from a module that used awscc

Releases of the module before this change created some resource types (the KMS key,
the queues, alarms, SSM parameters, state machines, the REST API and its stages, the
Cognito app clients and groups, the Glue tables and others) through the
`hashicorp/awscc` provider. The module now writes every one of them with
`hashicorp/aws`. Terraform cannot move a resource from one type to another, so the
upgrade adopts each of them instead, and nothing is recreated:

1. The deployment's state is read with `terraform state pull`, which needs neither
   the `awscc` provider nor Cloud Control.
2. For each `awscc` resource the new module writes with `hashicorp/aws`, an `import`
   block is written into `idp-adopt-awscc.tf` in the root configuration, with the
   import id filled in from the old resource's state. The new module's
   `idp-terraform.json` lists every such adoption (`adoptions`), and one `awscc`
   resource can become several (an API Gateway method becomes its method,
   integration and responses).
3. The old addresses are removed from state. The resources stay in AWS.
4. The plan imports each one at its new address. It may update an imported resource
   in place to the module's configuration (a stage's settings written separately, a
   Cognito app client's token validity expressed in hours), but it must not replace
   one.

Each `import` block names the instance the new module declares, not the instance key
the earlier module used, because a resource can have gained `count` between the two.
The stack KMS key (`CustomerManagedEncryptionKey`) and its alias are the case: 0.6.15
declared them with no `count`, and this module declares them with `count`, created only
while `CustomerManagedKmsKeyArn` is empty, so they are imported at `[0]`. Each target
in `adoptions` carries an `instanceKind` (`count`, `for_each` or `single`) that decides
the key: `[0]` for `count`, none for `single`, and the earlier string key for
`for_each`.

⚠️ **An upgrade that leaves an adopted resource out is refused, not completed.** When
the deployment's settings for the new module turn off a resource the earlier module
created through `awscc` (for example, setting `CustomerManagedKmsKeyArn` on an upgrade
from 0.6.15, which leaves the stack KMS key out), there is no instance to import it
at. Terraform refuses the plan with `Configuration for import target does not exist`,
`idp-cli` explains the refusal and names the imports a setting can leave out, and the
state is put back as it was. Nothing is destroyed and nothing is removed from state
without being imported, because the resource may hold data: data encrypted under the
KMS key cannot be read once the key is deleted. Upgrade with the settings the earlier
release had. `CustomerManagedKmsKeyArn` in particular is a creation-time choice that
no update can change in either direction (the module's key check refuses it, as the
stack's does), so for the stack KMS key this refusal is an earlier form of one the
upgrade would meet anyway: keep the parameter empty. For any other resource, change
the setting in a later deploy, whose ordinary plan shows what it does to the
resource, or decide what happens to the resource yourself and remove it from state
with `terraform state rm <address>` before you deploy again.
With a root configuration of your own, `terraform plan` reports the same error after
`idp-cli terraform adopt-awscc --apply`, but there nothing puts the state back: that
command has already removed the old address from state, and the resource is in AWS
with no address managing it. Keep the setting the earlier release had (for the stack
KMS key, `CustomerManagedKmsKeyArn` empty) so the import has an instance to land on,
and plan again. Deleting the matching `import` block leaves the resource unmanaged,
so do that only once you have decided its fate. To back out instead, import the
resource into its earlier `awscc` address with the earlier module, as the command's
back-out note says.

An adopted object may no longer exist in AWS: something deleted it outside
Terraform after the earlier release created it. An email subscription to the alerts
topic that was never confirmed is the common case, because SNS deletes an
unconfirmed email subscription after 48 hours. Terraform then refuses the whole plan
with `Cannot import non-existent remote object`. The same error also follows an
import id that names the wrong object, and the two cannot be told apart from it. So
`idp-cli deploy --terraform` reads which imports the error names and decides per
resource:

- A resource of a type AWS deletes on its own (`VANISHING_TYPES` in
  `idp_sdk/_core/terraform_adopt.py`: today `aws_sns_topic_subscription`), and that
  the module's `idp-terraform.json` lists in neither `statefulAddresses` nor
  `retainedAddresses`, has its import left out of `idp-adopt-awscc.tf`. A warning
  names it, and the plan creates it anew. A recreated email subscription sends a new
  confirmation message.
- Any other missing resource is refused, naming it, and the state is put back. For a
  stateful or retained one (a bucket, a table, a key, a user pool, a secret, a
  knowledge base), creating it anew would give the deployment an empty resource
  while hiding that the data is gone. For any other type, a wrong import id cannot
  be ruled out, and creating a second resource would leave the real one unmanaged.
  Find out what happened to it. If it is gone for good and you accept the loss,
  remove its earlier `awscc` address from state with `terraform state rm` and deploy
  again, and the plan creates it.

The check is Terraform's own read of each object, so it needs no permission beyond
what the plan already uses. In particular it makes no Cloud Control call, which an
account that denies `cloudformation:*` would refuse. With a root configuration of
your own, apply the same rule by hand: delete the `import` block of an email
subscription that no longer exists, and plan again.

With `idp-cli deploy --terraform`, all of this happens before the plan, and the plan
guard refuses a plan that leaves out an expected import or that deletes or replaces an
adopted resource, applying nothing. One replacement is accepted: a function's own
configuration (its URL, its asynchronous-invoke settings) whose replacement is forced
by its `function_name` alone, which happens when the plan replaces that function
under a new name, as the upgrade to the release whose functions are container images
does. Lambda deletes such a configuration with the function it belongs to. The
adoption file is deleted after the apply that performs the imports. When the plan
fails, or the guard refuses it, nothing has been applied, and the deploy puts the
state back as it was before it started, along with the adoption file: the old
addresses are in state again, so `idp-cli delete --terraform` still destroys those
resources, and the next deploy adopts them again. The deploy has already installed the
new module by then, so it also writes the `awscc` provider block those resources need
into `idp-awscc-leftovers.tf`, and the delete keeps a resource the module retains under
its earlier `awscc` address too (the customer managed key is one). Only a state the
deploy itself changed is put back, and only while nothing else has written it since: if
another apply (an operator sharing the backend) wrote it in between, the deploy leaves
the state and the adoption file as they are and logs that. A deploy that is killed
after step 3 and before its apply cannot put anything back, and one whose apply started
and failed leaves the state as the apply wrote it: the next deploy finds the old
addresses gone from state and the file still there, and retries the imports from it.
Deploy again before you delete such a deployment. An import that an apply which failed part
way already made is in state under its import id, and counts as done. One case the
retry does not handle by itself: if the failed apply already deleted an object an
import names (an asynchronous-invoke configuration, deleted with the function it
replaced), the retry refuses it as `planned as ['create'], not as an import`.
Delete that one `import` block from `idp-adopt-awscc.tf` and deploy again; the
module then creates the configuration on the new function.
The output names every adoption. Three kinds of `awscc` resource are not adopted:

- The Lambda layer versions (the `idp_common` layers) are destroyed and published
  again from the new release, as CloudFormation publishes a new version on every
  release upgrade. An imported layer version would keep the earlier release's
  library under the new release's functions, because an import cannot tell which
  content a version was published from. The functions move to the new versions in
  place.

- An API Gateway deployment whose logical id changed (SAM names one after a hash of the
  API's definition, and the templates rename theirs to take a new snapshot) is removed
  from state and left in the API, unused, rather than deleted: a stage may still point
  at it when the plan starts. The stage itself is adopted. For SAM's API, whose
  deployment also created its `Stage` stage, that stage is adopted from whichever
  earlier deployment the state holds.
- A resource the earlier module had and the new one does not (a later release removed
  it) is destroyed, as CloudFormation would delete it.

Destroying the layer versions and those resources goes through `awscc`, so for that
one upgrade `idp-cli` writes an `awscc` provider block into `idp-awscc-leftovers.tf`,
and deletes the file at the end of the deploy whose apply leaves no `awscc` resource in
state, so the directory no longer declares the `awscc` provider once the upgrade is
done. The file stays when the state cannot be read after the apply, or still holds an
`awscc` resource, and the deploy's output then includes a warning that names the file,
the reason and any remaining `awscc` addresses (the SDK returns it in
`StackDeploymentResult.notes`). The next deploy decides again and removes the file once
the state holds no `awscc` resource.

A root configuration you wrote yourself needs the same preparation once, before the
first `terraform plan` against the new module:

```bash
idp-cli terraform adopt-awscc --terraform-dir <your root directory> \
    --module <the new module's directory, zip or idp-terraform.json> \
    --module-address module.idp --apply
terraform plan   # must import every address in idp-adopt-awscc.tf and replace none
terraform apply
rm idp-adopt-awscc.tf
```

Without `--apply` it writes the import blocks and lists the addresses it would remove
from state, removing nothing. With `--apply` it also removes the earlier API Gateway
deployments described above. Keep the `awscc` provider in your root configuration for
that first apply only if the command lists `awscc` resources left to destroy; after
it, the root configuration needs no `awscc` provider.

### What keeps an upgrade from replacing a resource

Four things in the module do what CloudFormation does implicitly on an update:

- **`moved` blocks.** When a release renames a resource or moves it between nested
  stacks, its Terraform address changes, and without help Terraform would destroy
  the old resource and create a new one. Each release's module carries `moved`
  blocks for every address that changed since the previous release, and for every
  earlier release, so an upgrade that skips releases is covered too. A block is in
  the `moved.tf` of the module that holds both of its ends (`modules/<name>/moved.tf`
  in the module tree), and only a move between modules is in the root `moved.tf`.
  A nested stack that a release starts or stops creating conditionally gets a
  block too, because its module call changes between `module.<name>` and
  `module.<name>[0]`, which Terraform does not follow on its own. A resource a
  move ends at that has gained or lost `count` since gets a second block, from
  the instance key it no longer has to the one it has, so the move lands on that
  instance instead of destroying it and creating another under the same name.
  Terraform applies them as part of the plan; there is nothing to run.
- **`removed` blocks for a renamed custom resource.** When a release renames a
  custom resource because its old Delete handler would destroy what the new one
  takes over, a `moved` block would be wrong: the new resource would receive an
  Update instead of the Create it needs. The module instead carries a `removed`
  block for the old resource, with `lifecycle { destroy = false }`, in the
  `removed.tf` of the module that holds it (after any nested-stack rename). Terraform then drops the old resource
  from the state without invoking its handler, and creates the new one. Do not
  delete the `lifecycle` block: without it Terraform reads `removed` as a destroy
  and sends the old handler its Delete. Like the `moved` blocks, every later release
  carries these, so an upgrade that skips releases is covered, and a block naming a
  resource the deployment never had changes nothing. The manifest lists them as
  `forgottenAddresses`, and `idp-cli` refuses a plan that would delete one. This needs
  OpenTofu 1.10 or later.
- **Generated names are kept.** A name the module chose (a table's, a bucket's
  prefix, a role's) is kept for the life of the resource, as CloudFormation keeps a
  name it generated, so a later release that would derive it differently does not
  replace the resource.
- **Values that only a custom resource knows.** Some properties are filled from a
  custom resource's result, which Terraform cannot know until apply whenever that
  custom resource's inputs change. For a property that cannot change in place, such
  as the knowledge base id of the knowledge base's data source, Terraform would
  plan a replacement where CloudFormation, which sees the result, changes nothing.
  Where the result is known to be stable, the module keeps the stored value and
  replaces the resource only when one of its other inputs changes, which is when
  CloudFormation would.

A custom resource's physical id is recorded by the bridge, and a new id on an update
is treated as CloudFormation treats it: as a replacement, after which the bridge
sends the function a delete for the old id. Every first-party custom-resource
function reports the id it was sent when it handles an update, and on a create one
made from the stack name and the resource's logical id, so an update that runs the
function again replaces nothing. Before 0.6.18 a function that chose no id reported
its log stream name, which changes between runs; a deployment upgraded from such a
release keeps that id from then on. Up to 0.6.18 the deploy-time build resources
(`CodeBuildRun`, `DockerBuildRun` and the image repository's `EcrRepositoryCleanup`)
reported a new random id, `<stack>_<logical id>_<8 characters>`, on every run, so
an upgrade between such releases replaces them. 0.7.0 builds the images when it is
published and declares none of these resources, so an upgrade to it removes them.

Each role has a `time_sleep.<role>_iam_wait` that its dependants wait on while IAM
propagates its policies, replaced when the role's policies change. The wait is 20
seconds: in December 2026 a new role passed to Lambda was accepted 7.5 to 10.0
seconds after it was created over 74 trials in two Regions, and up to 14.2 seconds
in an earlier probe. Modules up to 0.7.0 waited 10 seconds; the first apply after an
upgrade from one of them updates every role's wait in place, which takes no time and
replaces nothing (measured with `hashicorp/time` 0.9.0, the lowest version the module
accepts, and 0.14.2). Modules up to 0.6.17
called the wait `<role>_iam`. An upgrade from one of those destroys each
`<role>_iam` and creates the `<role>_iam_wait` in its place, a wait and nothing
else, because replacing the old sleep in the same plan as removing a
policy it waited on is a dependency cycle Terraform refuses before applying
anything (`Error: Cycle`). The new sleep is `create_before_destroy`, which Terraform
then records on the role's policies, so a later release that removes a policy plans
without one.

A role's inline policies are named in the module by policy name, as IAM identifies
them: the address is `aws_iam_role_policy.<role>_<name>`, where `<role>` is the
role's own resource label and `<name>` is the policy name snake-cased, with the
role's logical id dropped from its front where SAM prefixed it, and prefixed with
`p` if what remains is all digits. For example, the policy `SmRolePolicy1` of the
role `SmRole` is `aws_iam_role_policy.sm_role_policy1`. A policy name written as an
intrinsic function is keyed by a hash of the expression instead.
So a release that adds a policy to a role, or reorders the role's list, updates the
role's other policies in place. Modules up to 0.6.16 named them by position (`<role>_<n>`), and
the upgrade from such a module moves each one, by name, to its new address.

⚠️ Those moves follow the 0.6.16 module's names. A deployment on an older module
(0.6.15, the first published) that upgrades straight past 0.6.16 is paired as if it
were on 0.6.16, so wherever a role's policy order differs between the two it can, as
on the 0.6.15 to 0.6.16 upgrade, finish the apply without one or more of that role's
inline policies. Comparing the two modules, the state machine role's policy that
lets it invoke the pipeline-hooks dispatcher is the one that differs. Run
`terraform plan` after the apply; if it shows an `aws_iam_role_policy` to create,
apply again. `idp-cli deploy --terraform` makes that check itself after such an
upgrade: it plans once more and warns, naming each inline policy still to be created,
and the remedy is to run the same deploy again. It does not apply that plan.

The plan check in `idp-cli deploy --terraform` is the backstop for anything these
miss. If you deploy the module from your own configuration, read the plan for
deletions of the addresses in `statefulAddresses` before applying.

A role the template leaves unnamed keeps the name it was created with for the life of
the deployment, as CloudFormation keeps a name it generated. So a deployment created
from a module that predates stack-prefixed role names keeps its `terraform-<timestamp>`
role names across upgrades; only a new deployment gets names a scoped deploying role
can create (see [Deploying with a scoped role](#deploying-with-a-scoped-role)).
Replacing a role is not contained to the role: custom resources that take its ARN are
updated, and their results are unknown until apply, which is the case the previous
section's third item handles.

In release 0.6.15 and earlier, any upgrade that changed the CloudFront
security-headers policy (its Content-Security-Policy, for example)
stopped part way through the apply at
`awscc_cloudfront_response_headers_policy.security_headers_policy`, with a Cloud
Control `ValidationException` naming `XSSProtection`: the provider sent back the
empty object it had stored for that unset header. The policy sets
`X-XSS-Protection: 0` explicitly, and is now an `aws_cloudfront_response_headers_policy`,
which keeps no empty object for an unset header. CloudFormation deployments were
never affected.

The two Lambda asynchronous-invocation settings (for the queue sender and the
reporting rollup function) failed the same way while they were
`awscc_lambda_event_invoke_config`, so earlier modules replaced them on any change to
their settings. They are now `aws_lambda_function_event_invoke_config`, which
`hashicorp/aws` updates in place and which reads Lambda's unset destination back as
none, so a change to them is an in-place update again.

Read the release's `CHANGELOG.md` entries and any migration guide for the release
before upgrading, as for a CloudFormation stack: configuration changes and upgrade
actions apply to both.

## How the translation is checked

A translation from CloudFormation to Terraform cannot be proved equivalent by
reading it, so three independent checks look at different things:

| Check | When it runs | What it shows |
|---|---|---|
| The translator's own checks and `terraform validate` on every pinned Terraform and OpenTofu release | every pull request | every type, property and value in the templates is translated and reaches the Terraform; no data-holding resource depends on a value Terraform cannot know at plan time without a declared reason; the module loads and type-checks |
| A static security scan of both, compared resource by resource | every pull request | no Terraform resource fails a security rule that its CloudFormation source passes, beyond a short list of explained exceptions (mostly on the custom-resource bridge the module adds); findings on rules only the Terraform scanner has are pinned per rule, so a new one fails too. The repository's SRT scan does not cover the generated module, which is never committed; this scan is what covers it |
| A property comparison of a Terraform deployment with a CloudFormation deployment of the same release and parameters, every resource of both read back from AWS | release validation | the two deployments store the same configuration, beyond explained differences |

The first check also runs `fmt -check -recursive` with every pinned binary over
each template variant's module and over the root files `idp-cli deploy --terraform`
writes, so the generated Terraform is already in `terraform fmt`'s layout and a
repository that gates on `terraform fmt -check` accepts the module and those files
as written.

None of the three plans or applies on a pull request. The full stack has been
applied, re-planned and destroyed in a development account (see the developer
notes linked below); the property comparison has been run on one nested stack and
not yet on the full stack.

## Security scanner findings on the module

The CloudFormation templates record the scanner findings that were reviewed and
accepted, either as a `# checkov:skip=<rule>: <reason>` comment inside a resource or
as a cfn_nag `rules_to_suppress` entry in its `Metadata`. The module carries a
checkov suppression over as `#checkov:skip=<rule>:<reason>` inside every Terraform
resource block generated from that CloudFormation resource, with the same reason,
when checkov's Terraform rule inspects the same setting and fails in the same cases
as its CloudFormation rule. That covers the Lambda dead-letter and concurrency
rules, the ECR, DynamoDB, CloudWatch Logs, CloudFront, WAF and S3 access-logging
rules the templates suppress, and the IAM write-access rule, which checkov numbers
`CKV_AWS_111` for CloudFormation and `CKV_AWS_290` for Terraform. The list of
rules, and the reason each pair is the same rule, is
[`SUPPRESSION_EQUIVALENTS` in the translator](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/terraform/translator/idp_tf/suppressions.py).

So checkov run over the module reports those findings as skipped, with the reason
the template gives. It still reports:

- the suppressions in the table below, which are not carried. cfn_nag has no
  Terraform rules, and a checkov rule whose Terraform version fails in cases its
  CloudFormation version passes is not carried, because the recorded review did not
  consider those cases. The rules in that position are named above the table;
- findings on rules that exist only for Terraform, such as X-Ray tracing on Lambda
  functions. Their accepted counts and reasons are pinned in
  [`scripts/terraform_scan_tf_only_baseline.json`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/terraform_scan_tf_only_baseline.json);
- findings the CloudFormation templates fail without a recorded suppression, which
  a checkov scan of the templates reports too.

`make terraform-scan-diff`, part of `make terraform-check` on every pull request,
compares a checkov scan of each CloudFormation template with one of the module
generated from it: the main template's module, and the module of each in-tree
feature-platform extension (the module `idp-feature-cli publish --terraform`
publishes), each compared with its own template. A Terraform finding the
CloudFormation side does not have fails the gate unless
[`scripts/terraform_scan_baseline.json`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/terraform_scan_baseline.json)
explains it for that one resource; an extension's resources are named
`extension:<dir>/<LogicalId>` there.

Other scanners, such as Trivy, read their own suppression comments with their own
rule identifiers. The module does not carry suppressions for them, so they report
every finding they detect.

<details>
<summary>Suppressions recorded in the templates and not carried into the module</summary>

The table is generated from the templates by `python -m idp_tf.suppressions`, run
in `terraform/translator`, and a test fails when it is out of date.

<!-- uncarried-suppressions:begin (generated; see terraform/translator/idp_tf/suppressions.py) -->

- checkov `CKV_AWS_173` is not carried: checkov's Terraform rule also fails a function with a KMS key and no environment variables, which the CloudFormation rule passes.
- checkov `CKV_AWS_99` is not carried: checkov's Terraform rule requires KMS modes and keys the CloudFormation rule does not.

| Rule | Reason recorded in the template | Resources |
|---|---|---|
| cfn_nag `F3` | bedrock-agentcore:* covers the AgentCore Gateway and gateway target lifecycle (list, get, create, update, delete); the CloudWatch Logs actions are the deletes that remove the log group and delivery resources older gateways created, and are not wildcards | `AgentCoreGatewayManagerFunction` |
| cfn_nag `F38` | PassRole is required to delegate the execution role to the Bedrock AgentCore Gateway service, and is scoped to the single AgentCoreGatewayExecutionRole ARN | `AgentCoreGatewayManagerFunction` |
| cfn_nag `W11` | CloudWatch Logs log-delivery actions (CreateLogDelivery, GetLogDelivery, UpdateLogDelivery, DeleteLogDelivery, ListLogDeliveries, PutResourcePolicy, DescribeResourcePolicies, DescribeLogGroups) accept no resource ARN; Step Functions needs them to deliver execution logs to the stack's log group | `WORKFLOWSSTACK/WorkflowStateMachineRole` |
| cfn_nag `W11` | CloudWatch does not support resource-level permissions | `PATTERNSTACK/MLflowLoggerFunction` |
| cfn_nag `W11` | CloudWatch, bedrock:ListDataAutomationProjects and textract:ListProjects do not support resource-level permissions | `APIRESOLVERSTACK/SyncBdaIdpResolverFunction` |
| cfn_nag `W11` | Cloudwatch does not support resource-level permissions | `PATTERNSTACK/BDACompletionFunction`, `PATTERNSTACK/BDAProcessResultsFunction`, `PATTERNSTACK/ClassificationFunction`, `PATTERNSTACK/InvokeBDAFunction`, `PATTERNSTACK/ProcessResultsFunction`, `PATTERNSTACK/RuleValidationFunction`, `PATTERNSTACK/RuleValidationOrchestrationFunction`, `PATTERNSTACK/RuleValidationPolicyClassificationFunction`, `PATTERNSTACK/SummarizationFunction`, `PATTERNSTACK/TestExecutionAggregationFunction` |
| cfn_nag `W11` | Cloudwatch does not support resource-level permissions, and Bedrock should support any enabled Bedrock model_id or inference profile | `PATTERNSTACK/AssessmentFunction`, `PATTERNSTACK/ExtractionFunction`, `PATTERNSTACK/ShardRuntimeFunction` |
| cfn_nag `W11` | Every statement is scoped to the InputBucket, the CMK, or the GuardDuty-managed rule name prefix; no wildcard resources | `MalwareScanRole` |
| cfn_nag `W11` | Role requires * for Bedrock marketplace and CloudWatch Metrics | `ChatStreamProcessorFunction`, `ChatWithDocumentProcessorFunction` |
| cfn_nag `W11` | Role requires * resource access for CloudWatch Dashboards | `DashboardMergerFunction` |
| cfn_nag `W11` | Role requires * resource access for CloudWatch Metrics and Logs | `AgentChatProcessorFunction`, `AgentProcessorFunction`, `BlueprintOptimizationFunction`, `DiscoveryProcessorFunction`, `PATTERNSTACK/EvaluationFunction`, `SaveReportingDataFunctionV2`, `WorkflowTracker` |
| cfn_nag `W11` | Role requires * resource access for Marketplace | `DOCUMENTKB/KnowledgeBaseServiceRole` |
| cfn_nag `W11` | Role requires * resource access for Marketplace and CloudWatch Metrics and Logs | `APIRESOLVERSTACK/QueryKnowledgeBaseResolverFunction` |
| cfn_nag `W11` | Role requires * resource access for Marketplace, CloudWatch Metrics and Logs | `APIRESOLVERSTACK/AgentChatResolverFunction` |
| cfn_nag `W11` | Specified permissions do not appy to specific resources | `DOCUMENTKB/OpenSearchLambdaExecutionRole` |
| cfn_nag `W11` | Textract DetectDocumentText API and Cloudwatch APIs do not support resource-level permissions | `PATTERNSTACK/OCRFunction` |
| cfn_nag `W11` | The VPC network-interface actions need Resource * (Lambda's documented policy); every other statement names its resource | `WebUIDeployerRole` |
| cfn_nag `W11` | The s3vectors bucket statements are scoped to this account and Region with the bucket segment left as a wildcard (bucket/*): the handler sanitizes the bucket name it derives from the stack name, and a template-side copy of that name (S3VectorBucketNameLowercaseG2) matches it only for stack names the parent stack produces, so narrowing the create grant to it would make Create fail for any other name. The index name is exact. ListIndexes, and DeleteIndex on any index, are granted only on this stack's own bucket, named exactly, because a mismatch there falls back to deleting the named index. What remains unscoped is the Bedrock knowledge base control plane (Create/Delete/Get/Update/ListKnowledgeBases), whose knowledge base id is service-generated and does not exist at create time. iam:PassRole is not granted here; S3VectorManagerPassRolePolicy grants it on KnowledgeBaseServiceRole alone. | `DOCUMENTKB/S3VectorManagerRole` |
| cfn_nag `W11` | Wildcard resource required as AgentCore Gateway ARNs are dynamically generated and unknown at deployment time | `AgentCoreGatewayManagerFunction` |
| cfn_nag `W11` | X-Ray daemon actions and CloudWatch Logs log-delivery actions genuinely require Resource=*: the X-Ray tracing API accepts no resource ARN, and CloudWatch Logs log-delivery calls (logs:CreateLogDelivery / GetLogDelivery / UpdateLogDelivery / DeleteLogDelivery / ListLogDeliveries) also accept no resource ARN. The sibling DataMartRollupFunction role at line 5497 carries an equivalent W12 suppression for the same reason. | `DataMartMigrationStateMachineRole` |
| cfn_nag `W11` | aws-marketplace and logs:DescribeLogGroups APIs do not support resource-level permissions | `AgentCoreMCPHandlerFunction` |
| cfn_nag `W11` | cloudformation:ListImports has no resource-level permissions; the VPC network-interface actions need Resource * (Lambda's documented policy) | `ImageBootstrapRole` |
| cfn_nag `W11` | cloudwatch:PutMetricData does not support resource-level permissions; the statement is limited to this stack's metric namespace by a condition | `PATTERNSTACK/ApplyReviewChangesFunction`, `PATTERNSTACK/RoutingFunction` |
| cfn_nag `W11` | cloudwatch:PutMetricData takes no resource-level permissions; it is scoped by namespace condition | `ReviewQueueSweeperFunction`, `TestRunSweeperFunction` |
| cfn_nag `W11` | servicequotas:GetServiceQuota and ListServiceQuotas APIs do not support resource-level permissions | `CalculateCapacityFunction` |
| cfn_nag `W12` | Lambda requires CloudWatch logs permissions | `APIRESOLVERSTACK/AbortTestRunsResolverFunction`, `APIRESOLVERSTACK/AbortWorkflowResolverFunction`, `APIRESOLVERSTACK/BulkReviewResolverFunction`, `APIRESOLVERSTACK/BulkReviewWorkerFunction`, `APIRESOLVERSTACK/ConfigurationResolverFunction`, `APIRESOLVERSTACK/CopyToBaselineResolverFunction`, `APIRESOLVERSTACK/CreateDocumentResolverFunction`, `APIRESOLVERSTACK/DeleteDocumentResolverFunction`, `APIRESOLVERSTACK/DeleteTestsResolverFunction`, `APIRESOLVERSTACK/DiscoveryUploadResolverFunction`, `APIRESOLVERSTACK/DocumentVersionsResolverFunction`, `APIRESOLVERSTACK/GetFileContentsResolverFunction`, `APIRESOLVERSTACK/GetSampleDocumentResolverFunction`, `APIRESOLVERSTACK/ListDocumentsByDateRangeResolverFunction`, `APIRESOLVERSTACK/NotificationsResolverFunction`, `APIRESOLVERSTACK/ProcessChangesResolverFunction`, `APIRESOLVERSTACK/QueryKnowledgeBaseResolverFunction`, `APIRESOLVERSTACK/ReprocessDocumentResolverFunction`, `APIRESOLVERSTACK/ReviewQueuesResolverFunction`, `APIRESOLVERSTACK/SendChatDocumentMessageResolverFunction`, `APIRESOLVERSTACK/TestResultsResolverFunction`, `APIRESOLVERSTACK/TestRunnerFunction`, `APIRESOLVERSTACK/TestSetResolverFunction`, `APIRESOLVERSTACK/UploadResolverFunction`, `BlueprintOptimizationFunction`, `DiscoveryProcessorFunction`, `TestFileCopierFunction`, `TestSetFileCopierFunction` |
| cfn_nag `W12` | cloudwatch:GetMetricData and resourcegroupstaggingapi:GetResources require * resource - no partition-level scoping available | `DataMartRollupFunction` |
| cfn_nag `W12` | lambda:CreateEventSourceMapping accepts no resource ARN; the statement is conditioned on lambda:FunctionArn naming the trigger function | `WORKFLOWSSTACK/WorkflowTriggersApiPolicy` |
| cfn_nag `W35` | This is the logging destination bucket - does not require its own access logging | `LoggingBucket` |
| cfn_nag `W58` | DLQ not required for Cfn Custom Resource function | `AgentChatProcessorFunction`, `AgentProcessorFunction`, `DOCUMENTKB/S3VectorManagerFunction`, `DOCUMENTKB/StartIngestionJobFunction` |
| cfn_nag `W58` | DLQ not required: invoked synchronously by the API dispatcher, which returns errors to the caller | `APIRESOLVERSTACK/AgentChatResolverFunction`, `APIRESOLVERSTACK/GetStepFunctionExecutionResolverFunction`, `APIRESOLVERSTACK/ValueProtectionResolverFunction` |
| cfn_nag `W58` | Lambda function has permission to write CloudWatch Logs via the attached IAM role | `APIRESOLVERSTACK/SyncBdaIdpResolverFunction` |
| cfn_nag `W70` | Minimum TLS version is determined by CloudFrontDefaultCertificate true | `CloudFrontDistribution` |
| cfn_nag `W76` | Suppressing W76: SPCM for IAM policy document is higher than 25 | `AgentChatProcessorFunction`, `AgentProcessorFunction`, `PATTERNSTACK/ExtractionFunction`, `PATTERNSTACK/ShardRuntimeFunction` |
| cfn_nag `W78` | Point-in-time recovery not required for concurrency tracking table as data is transient | `ConcurrencyTable` |
| cfn_nag `W84` | Created before the stack's KMS key, which the preflight check gates; logs image digests, counts, stack names and the supplied key ARN only | `ImageBootstrapLogGroup` |
| cfn_nag `W92` | Concurrency is bounded by the event source mapping's MaximumConcurrency and the job lock, not reserved concurrency | `APIRESOLVERSTACK/BulkReviewWorkerFunction` |
| cfn_nag `W92` | Custom resource scales on demand; no reserved concurrency needed | `WebUIClientOAuthUrlsFunction` |
| cfn_nag `W92` | Function does not require concurrent execution limits as it is designed to scale based on demand | `PATTERNSTACK/AssessmentFunction`, `PATTERNSTACK/BDACompletionFunction`, `PATTERNSTACK/BDAProcessResultsFunction`, `PATTERNSTACK/ClassificationFunction`, `PATTERNSTACK/ExtractionFunction`, `PATTERNSTACK/InvokeBDAFunction`, `PATTERNSTACK/MLflowLoggerFunction`, `PATTERNSTACK/OCRFunction`, `PATTERNSTACK/ProcessResultsFunction`, `PATTERNSTACK/RuleValidationFunction`, `PATTERNSTACK/RuleValidationOrchestrationFunction`, `PATTERNSTACK/RuleValidationPolicyClassificationFunction`, `PATTERNSTACK/ShardRuntimeFunction`, `PATTERNSTACK/SummarizationFunction`, `PATTERNSTACK/TestExecutionAggregationFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency | `APIRESOLVERSTACK/ListDocumentsGSIResolverFunction`, `BackfillTriggerFunction`, `BackfillWorkerFunction`, `CalculateCapacityResolverFunction`, `CircuitBreakerManagerFunction`, `CompleteSectionReviewFunction`, `FinetuningDeploymentHandlerFunction`, `FinetuningJobCreatorFunction`, `FinetuningJobStatusCheckerFunction`, `FinetuningJobsResolverFunction`, `FinetuningListDocumentsFunction`, `FinetuningMergeDataFunction`, `FinetuningProcessDocumentFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryAnalyzeFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryClusterFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryEmbedFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoverySaveFunction`, `MultiDocDiscoveryPrepareFunction`, `UserManagementFunction`, `UserSyncFunction`, `VersionCheckResolverFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency (one-shot CFN custom resource) | `MeteringHourMigrationFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency as it scales based on demand | `APIRESOLVERSTACK/AbortTestRunsResolverFunction`, `APIRESOLVERSTACK/AbortWorkflowResolverFunction`, `APIRESOLVERSTACK/AgentChatResolverFunction`, `APIRESOLVERSTACK/AgentRequestHandlerFunction`, `APIRESOLVERSTACK/CircuitBreakerResolverFunction`, `APIRESOLVERSTACK/ConfigurationResolverFunction`, `APIRESOLVERSTACK/CopyToBaselineResolverFunction`, `APIRESOLVERSTACK/CreateDocumentResolverFunction`, `APIRESOLVERSTACK/DeleteAgentChatSessionFunction`, `APIRESOLVERSTACK/DeleteDocumentResolverFunction`, `APIRESOLVERSTACK/DeleteTestsResolverFunction`, `APIRESOLVERSTACK/DiscoveryUploadResolverFunction`, `APIRESOLVERSTACK/DocumentVersionsResolverFunction`, `APIRESOLVERSTACK/GetAgentChatMessagesFunction`, `APIRESOLVERSTACK/GetFileContentsResolverFunction`, `APIRESOLVERSTACK/GetSampleDocumentResolverFunction`, `APIRESOLVERSTACK/GetStepFunctionExecutionResolverFunction`, `APIRESOLVERSTACK/ListAgentChatSessionsFunction`, `APIRESOLVERSTACK/ListAvailableAgentsFunction`, `APIRESOLVERSTACK/ListDocumentsByDateRangeResolverFunction`, `APIRESOLVERSTACK/ProcessChangesResolverFunction`, `APIRESOLVERSTACK/QueryKnowledgeBaseResolverFunction`, `APIRESOLVERSTACK/ReprocessDocumentResolverFunction`, `APIRESOLVERSTACK/SendChatDocumentMessageResolverFunction`, `APIRESOLVERSTACK/TestResultsResolverFunction`, `APIRESOLVERSTACK/TestRunnerFunction`, `APIRESOLVERSTACK/TestSetResolverFunction`, `APIRESOLVERSTACK/UploadResolverFunction`, `APIRESOLVERSTACK/ValueProtectionResolverFunction`, `AgentChatProcessorFunction`, `AgentCoreGatewayManagerFunction`, `AgentCoreMCPHandlerFunction`, `AgentProcessorFunction`, `BlueprintOptimizationFunction`, `CalculateCapacityFunction`, `ChatStreamProcessorFunction`, `ChatWithDocumentProcessorFunction`, `CognitoUserPoolEmailDomainVerifyFunction`, `DOCUMENTKB/CreateOSSIndexLambdaFunction`, `DOCUMENTKB/GetAdjustedStackNameFunction`, `DOCUMENTKB/GetSeedUrlsFunction`, `DOCUMENTKB/S3VectorManagerFunction`, `DOCUMENTKB/StartIngestionJobFunction`, `DashboardMergerFunction`, `DiscoveryProcessorFunction`, `ExternalIdPGroupMappingFunction`, `ExtractBenchProDeployerFunction`, `FccDatasetDeployerFunction`, `GetDomainLambda`, `InitializeConcurrencyTableLambda`, `LookupFunction`, `McpCredentialManagerFunction`, `McpIdentityInterceptorFunction`, `OcrBenchmarkDeployerFunction`, `PATTERNSTACK/BDAOCRProjectFunction`, `PATTERNSTACK/EvaluationFunction`, `PATTERNSTACK/TextractInsightsOCRProjectFunction`, `PostProcessingDecompressor`, `QueueProcessor`, `QueueSender`, `ResolveOIDCClientSecretFunction`, `RvlCdipNmpDeployerFunction`, `SaveReportingDataFunctionV2`, `TestFileCopierFunction`, `TestSetBucketAutoDeleteFunction`, `TestSetBucketNotificationFunction`, `TestSetFileCopierFunction`, `UpdateConfigurationFunction`, `UpdateSettingsFunction`, `W2DatasetDeployerFunction`, `WorkflowTracker` |
| cfn_nag `W92` | Function does not require reserved concurrency as it scales with UI polling demand | `APIRESOLVERSTACK/NotificationsResolverFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency as it scales with reviewer UI demand | `APIRESOLVERSTACK/BulkReviewResolverFunction`, `APIRESOLVERSTACK/ReviewQueuesResolverFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency; it runs once a day | `SectionVectorSweepFunction` |
| cfn_nag `W92` | Function does not require reserved concurrency; it runs only during stack operations | `McpDefaultCredentialFunction`, `McpInterceptorAttachFunction` |
| cfn_nag `W92` | Invoked once per document by the state machine, whose concurrency the queue processor bounds; a reserved concurrency would cap document throughput | `PATTERNSTACK/ApplyReviewChangesFunction`, `PATTERNSTACK/RoutingFunction` |
| cfn_nag `W92` | Lambda function does not need reserved concurrency | `APIRESOLVERSTACK/SyncBdaIdpResolverFunction`, `TestSetZipExtractorFunction` |
| cfn_nag `W92` | One-shot per stack update; no ReservedConcurrentExecutions required | `DataMartMigrationDispatcherFunction` |
| cfn_nag `W92` | Reserved concurrency not required | `ApiHandlerFunction`, `BatchPreProcessorFunction`, `ConfigurationCopyFunction`, `ReadPreviousIDPPatternFunction` |
| cfn_nag `W92` | Reserved concurrency not required; scales on demand | `APIRESOLVERSTACK/HttpApiDispatcherFunction` |
| cfn_nag `W92` | ReservedConcurrentExecutions=12 pins concurrency (was 1, bumped to accommodate the migration state machine's Map MaxConcurrency=8 + 3 scheduled crons + 1 headroom); the setting is present, not absent | `DataMartRollupFunction` |
| cfn_nag `W92` | Runs only during stack operations; reserved concurrency not needed | `CustomerManagedKmsKeyGrantCheckFunction`, `ImageBootstrapFunction`, `WebUIDeployerFunction` |
| checkov `CKV_AWS_173` | Env vars are non-sensitive (table names, ARNs) | `APIRESOLVERSTACK/HttpApiDispatcherFunction` |
| checkov `CKV_AWS_173` | Environment holds only the log level | `CustomerManagedKmsKeyGrantCheckFunction`, `DMNENGINESTACK/DmnEngineFunction`, `GetDomainLambda`, `ResolveOIDCClientSecretFunction`, `TestSetBucketAutoDeleteFunction`, `TestSetBucketNotificationFunction`, `UpdateSettingsFunction`, `WebUIClientOAuthUrlsFunction`, `WebUIDeployerFunction` |
| checkov `CKV_AWS_173` | Environment holds table and bucket names and the log level | `WORKFLOWSSTACK/DocumentSignalFunction` |
| checkov `CKV_AWS_173` | Environment holds table and bucket names, an ARN prefix and the log level | `WORKFLOWSSTACK/WorkflowTriggerFunction` |
| checkov `CKV_AWS_173` | Environment holds table names, the engine function name and the log level | `WORKFLOWSSTACK/WorkflowsApiFunction` |
| checkov `CKV_AWS_173` | Environment holds table names, the engine function name, an ARN prefix and the log level | `WORKFLOWSSTACK/WorkflowStepsFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration | `FinetuningDeploymentHandlerFunction`, `FinetuningJobCreatorFunction`, `FinetuningJobStatusCheckerFunction`, `FinetuningJobsResolverFunction`, `FinetuningListDocumentsFunction`, `FinetuningMergeDataFunction`, `FinetuningProcessDocumentFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values | `APIRESOLVERSTACK/AbortTestRunsResolverFunction`, `APIRESOLVERSTACK/DeleteTestsResolverFunction`, `APIRESOLVERSTACK/TestResultsResolverFunction`, `APIRESOLVERSTACK/TestSetResolverFunction`, `MeteringHourMigrationFunction`, `TestSetZipExtractorFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (Cognito pool and group IDs) | `UserManagementFunction`, `UserSyncFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (DynamoDB table name) | `CompleteSectionReviewFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (bucket name, prefix, log level) | `VersionCheckResolverFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (bucket names and log level) | `TestFileCopierFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (log level and feature flags) | `CalculateCapacityFunction` |
| checkov `CKV_AWS_173` | Environment variables contain non-sensitive configuration values (log level only) | `BackfillTriggerFunction`, `CalculateCapacityResolverFunction`, `ReadPreviousIDPPatternFunction` |
| checkov `CKV_AWS_173` | Environment variables contain only configuration | `DataMartMigrationDispatcherFunction`, `DataMartRollupFunction` |
| checkov `CKV_AWS_173` | Environment variables contain only non-sensitive configuration | `ChatStreamProcessorFunction`, `ChatWithDocumentProcessorFunction` |
| checkov `CKV_AWS_173` | Environment variables contain only non-sensitive configuration values (log levels, table names) - no secrets or PII | `APIRESOLVERSTACK/ListDocumentsGSIResolverFunction` |
| checkov `CKV_AWS_173` | Environment variables do not contain sensitive data | `APIRESOLVERSTACK/CircuitBreakerResolverFunction`, `APIRESOLVERSTACK/SendChatDocumentMessageResolverFunction`, `BackfillWorkerFunction`, `CircuitBreakerManagerFunction`, `PATTERNSTACK/ShardRuntimeFunction` |
| checkov `CKV_AWS_173` | Environment variables do not contain sensitive data - only configuration values | `APIRESOLVERSTACK/ListDocumentsByDateRangeResolverFunction`, `PATTERNSTACK/MLflowLoggerFunction`, `PATTERNSTACK/RuleValidationOrchestrationFunction`, `PATTERNSTACK/TestExecutionAggregationFunction` |
| checkov `CKV_AWS_173` | Environment variables do not contain sensitive data - only configuration values like feature flags and non-sensitive settings | `APIRESOLVERSTACK/AbortWorkflowResolverFunction`, `APIRESOLVERSTACK/AgentChatResolverFunction`, `APIRESOLVERSTACK/AgentRequestHandlerFunction`, `APIRESOLVERSTACK/ConfigurationResolverFunction`, `APIRESOLVERSTACK/CopyToBaselineResolverFunction`, `APIRESOLVERSTACK/CreateDocumentResolverFunction`, `APIRESOLVERSTACK/DeleteAgentChatSessionFunction`, `APIRESOLVERSTACK/DeleteDocumentResolverFunction`, `APIRESOLVERSTACK/DiscoveryUploadResolverFunction`, `APIRESOLVERSTACK/DocumentVersionsResolverFunction`, `APIRESOLVERSTACK/GetAgentChatMessagesFunction`, `APIRESOLVERSTACK/GetStepFunctionExecutionResolverFunction`, `APIRESOLVERSTACK/ListAgentChatSessionsFunction`, `APIRESOLVERSTACK/ListAvailableAgentsFunction`, `APIRESOLVERSTACK/ProcessChangesResolverFunction`, `APIRESOLVERSTACK/QueryKnowledgeBaseResolverFunction`, `APIRESOLVERSTACK/ReprocessDocumentResolverFunction`, `APIRESOLVERSTACK/SyncBdaIdpResolverFunction`, `APIRESOLVERSTACK/TestRunnerFunction`, `APIRESOLVERSTACK/UploadResolverFunction`, `AgentChatProcessorFunction`, `AgentCoreGatewayManagerFunction`, `AgentCoreMCPHandlerFunction`, `AgentProcessorFunction`, `BlueprintOptimizationFunction`, `CognitoUserPoolEmailDomainVerifyFunction`, `ConfigurationCopyFunction`, `DOCUMENTKB/CreateOSSIndexLambdaFunction`, `DOCUMENTKB/GetAdjustedStackNameFunction`, `DOCUMENTKB/GetSeedUrlsFunction`, `DOCUMENTKB/S3VectorManagerFunction`, `DOCUMENTKB/StartIngestionJobFunction`, `DashboardMergerFunction`, `DiscoveryProcessorFunction`, `ExtractBenchProDeployerFunction`, `FccDatasetDeployerFunction`, `InitializeConcurrencyTableLambda`, `LookupFunction`, `OcrBenchmarkDeployerFunction`, `PATTERNSTACK/AssessmentFunction`, `PATTERNSTACK/BDACompletionFunction`, `PATTERNSTACK/BDAProcessResultsFunction`, `PATTERNSTACK/ClassificationFunction`, `PATTERNSTACK/EvaluationFunction`, `PATTERNSTACK/ExtractionFunction`, `PATTERNSTACK/InvokeBDAFunction`, `PATTERNSTACK/OCRFunction`, `PATTERNSTACK/ProcessResultsFunction`, `PATTERNSTACK/RuleValidationFunction`, `PATTERNSTACK/RuleValidationPolicyClassificationFunction`, `PATTERNSTACK/SummarizationFunction`, `PostProcessingDecompressor`, `QueueProcessor`, `QueueSender`, `RvlCdipNmpDeployerFunction`, `SaveReportingDataFunctionV2`, `TestSetFileCopierFunction`, `UpdateConfigurationFunction`, `W2DatasetDeployerFunction`, `WorkflowTracker` |
| checkov `CKV_AWS_173` | Environment variables do not contain sensitive data - only group name mappings | `ExternalIdPGroupMappingFunction` |
| checkov `CKV_AWS_173` | Environment variables hold no sensitive data | `McpDefaultCredentialFunction`, `McpInterceptorAttachFunction` |
| checkov `CKV_AWS_173` | Environment variables hold only a table name, log level and stack name - no sensitive data | `APIRESOLVERSTACK/NotificationsResolverFunction` |
| checkov `CKV_AWS_173` | Environment variables hold only resource names and settings - no sensitive data | `ReviewQueueSweeperFunction`, `TestRunSweeperFunction` |
| checkov `CKV_AWS_173` | Environment variables hold only resource names, log level and stack name - no sensitive data | `APIRESOLVERSTACK/BulkReviewResolverFunction`, `APIRESOLVERSTACK/BulkReviewWorkerFunction` |
| checkov `CKV_AWS_173` | Environment variables hold only resource names, the engine alias ARN, log level and stack name - no sensitive data | `APIRESOLVERSTACK/ReviewQueuesResolverFunction` |
| checkov `CKV_AWS_173` | Environment variables hold only the log level | `ImageBootstrapFunction`, `UpgradeNeutraliserFunction` |
| checkov `CKV_AWS_173` | Environment variables hold resource names and ids only | `McpCredentialManagerFunction`, `McpIdentityInterceptorFunction` |
| checkov `CKV_AWS_173` | Environment variables hold resource names only | `APIRESOLVERSTACK/ValueProtectionResolverFunction`, `SectionVectorSweepFunction` |
| checkov `CKV_AWS_173` | Environment variables hold table and bucket names and the log level, no secret | `PATTERNSTACK/ApplyReviewChangesFunction` |
| checkov `CKV_AWS_173` | Environment variables hold table and bucket names, the engine alias ARN and the log level, no secret | `PATTERNSTACK/RoutingFunction` |
| checkov `CKV_AWS_173` | No sensitive env vars | `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryAnalyzeFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryClusterFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoveryEmbedFunction`, `MULTIDOCDISCOVERYSTACK/MultiDocDiscoverySaveFunction`, `MultiDocDiscoveryPrepareFunction` |
| checkov `CKV_AWS_99` | Encryption is already enabled with SSE-KMS | `DocumentSectionsCrawlerSecurityConfigurationV2` |

<!-- uncarried-suppressions:end -->

</details>

## Differences from CloudFormation and current limitations

A Terraform deployment runs the same functions with the same configuration as a
CloudFormation deployment of the same version, but these things differ:

- A REST API's resource policy set by its `Policy` property names the API as
  `arn:<partition>:execute-api:<region>:<account>:*/...` where the template writes the
  shorthand `execute-api:/...`, which API Gateway expands to the API's own id. A policy
  inside an API's OpenAPI body is left as written. The
  policy cannot name its own API's id, and the shorthand never matches what API Gateway
  stores, so every plan would update it again. In a policy attached to one API the
  wildcard names that API. This applies to the workflows stack's IAM-authorized API and
  to a private (`ApiGatewayVisibility=PRIVATE`) API.

- The external OIDC identity provider's client secret is read from Secrets Manager
  (its `AWSCURRENT` version) at every plan, so a client secret you rotate there
  reaches the identity provider at the next apply. A CloudFormation stack reads it
  only when the custom resource that resolves it is updated. See
  [Secret values in plan and apply output](#secret-values-in-plan-and-apply-output).

- The web UI client writes the refresh token's lifetime in hours with every unit
  named (720 hours by default), where CloudFormation's client holds 30 with no units:
  the same 30 days. The provider cannot hold a units block under a condition without
  changing the client on every plan. The Glue crawler's security configuration names
  its CloudWatch and job-bookmark encryption as `DISABLED`, which the provider
  requires, where CloudFormation's names neither; Glue reads both the same. A queue the
  template does not size gets SQS's default when it is created, 1 MiB today, as under
  CloudFormation, and keeps the size it was created with; releases up to 0.6.18 created
  their queues through `awscc`, which also left the size to SQS.

- A feature-platform extension (see [Feature Platform](./feature-platform.md))
  installs beside the Terraform deployment either as a CloudFormation stack of its
  own (`idp-feature-cli deploy`) or as a Terraform module with its own root
  configuration and state (`idp-feature-cli deploy --terraform`, the configuration
  the web UI generates; see
  [Terraform hosts](./feature-platform-developer-guide.md#terraform-hosts---terraform)).
  A CloudFormation deployment's web UI opens the CloudFormation console instead.
  The cost of both is reported: the rollup finds extension functions under
  `aws:cloudformation:stack-name`, which a stack's carry, and under `idp:stack-name`,
  which a module's carry, each with the value `<stack name>-feature-<id>`, beside its
  `idp:stack-name` query for the deployment's own functions. A module reads each
  host value as an `aws_ssm_parameter` data source, which Terraform reads again on
  every plan, so a re-apply picks up a value the host has changed; a stack picks
  it up only on an update that submits its template again.
- Each release from 0.7.1 on publishes the headless module to each of its Regions beside the
  standard one (`idp-cli publish --terraform --headless`), so `idp-cli deploy
  --terraform --headless` finds `idp-terraform-headless-latest.json` in the release
  buckets. The GovCloud module is published only by a publish that also produced
  that template variant (`idp-cli publish --terraform --govcloud`). If
  `idp-terraform-<variant>-latest.json` is not present in your Region's bucket, that
  variant has not been published there as a module.
- `aws cloudformation list-stack-resources --stack-name <name>` shows only the label's
  one resource. The translation to the deployment's real resources is done by the
  SDK's hook, not by AWS, so the AWS CLI, the CloudFormation console's Resources tab
  and any tool that does not import `idp_sdk` see only the label. Use `terraform state
  list`, or the resource directory named by `TerraformResourceDirectory`.
- The reporting data-mart rollup function looks the deployment's stacks up through
  CloudFormation from inside the deployment, and finds its functions by a stack-name
  tag. In a Terraform deployment the module gives that function the resource
  directory's location (`IDP_TF_RESOURCE_DIRECTORY`) and read access to that one
  object, `idp_common` answers its stack lookups from it, and every function carries
  an `idp:stack-name` tag in place of CloudFormation's reserved
  `aws:cloudformation:stack-name`. A CloudFormation deployment never sets that
  variable and is unaffected.
- Physical names differ. CloudFormation generates names like
  `<stack>-<LogicalId>-<random>`; the module generates `<stack>-<LogicalId>-<hash>`
  for resources the template leaves unnamed. A deployment created by a module that
  used `awscc` keeps the names Cloud Control generated for those resources.
- The module adds resources of its own: the custom-resource bridge (a Lambda function
  named `<stack>-cfn-bridge`, its role, log group and an S3 bucket), the label stack
  with its template and resource directory in that bucket, and the IAM-propagation
  waits.
- The Cognito app client's callback and logout URLs have one writer, the
  `WebUIClientOAuthUrlsG2` custom resource, in every hosting mode. The client ignores
  later changes to those lists, and the custom resource writes the URLs the template
  declares, plus the API Gateway Web UI's URLs with `WebUIHosting=APIGateway`. So a
  module with `WebUIHosting=CloudFront` also creates that custom resource's function,
  role and log group, which a CloudFormation stack creates only for API Gateway
  hosting. See [API Gateway hosting](apigateway-hosting.md#oauth--cognito-callbacks).
- On the upgrade to the release whose functions are container images, the functions
  that were already images (the pattern stack's and the multi-document stack's) are
  replaced once under a new generated name, where CloudFormation updates them in
  place; every other function is replaced on both.
- The Cognito user pool's domain is kept for the life of the user pool, where
  CloudFormation would replace it if `GetDomainG2` returned a different value; it
  returns the pool's existing prefix, so the two agree.
- A managed IAM policy keeps the description it was created with. A description
  forces a new policy, which CloudFormation creates under a new generated name; the
  module keeps a policy's name for its life, so it keeps the description too (see
  [Upgrading to the release whose functions are container images](#upgrading-to-the-release-whose-functions-are-container-images)).
  The policy's statements are updated as usual.
- A failed apply is not rolled back, as described under [Deploying](#deploying).
- The template's `Rules` are checked at plan rather than at submit, and a rule whose
  inputs are not known until apply is checked during the apply; see
  [Using the module beside your own resources](#using-the-module-beside-your-own-resources).
- The full stack has been applied, re-planned with no changes, and destroyed with both
  Terraform and OpenTofu, in a development account. The standard module has also been
  applied with `DeployInVPC=true` into a VPC with private subnets, NAT egress and an
  `execute-api` interface endpoint, in `us-east-1` with Terraform: it re-planned with no
  changes, processed a sample document end to end with the pipeline's functions in the
  VPC, and was destroyed. The headless module has been applied with every
  `cloudformation:` action denied, re-planned with no changes, processed a sample
  document end to end and destroyed, in `us-west-2` with Terraform, by `make
  stacktest-terraform-no-cloudformation`, which release validation runs against each
  release's headless module. The GovCloud module is validated offline on every pull
  request, and has been applied in a commercial Region (`us-west-2`, with Terraform,
  the document knowledge base on OpenSearch Serverless as the module sets it): it
  created no CloudFront resource and no Lambda function URL, served the web UI through
  API Gateway, was updated to the commercial `lending-package-sample` preset (the
  module's own preset names GovCloud model IDs, which a commercial Region rejects),
  processed a sample document end to end, re-planned with no changes, and was
  destroyed. It has not been applied in a GovCloud Region, so GovCloud service and
  model availability are untested.
- `terraform validate` and `plan` print deprecation warnings for `hash_key` and
  `range_key` on the DynamoDB tables. They are warnings from version 6 of the `aws`
  provider and do not affect the deployment.
- A DynamoDB table whose encryption follows a condition, such as an extension's
  optional key parameter, gets the same key as under CloudFormation when it is
  created. A later change to or from the AWS-owned key is planned as an in-place
  update; that change has not been applied to a live deployment. A later change
  from a customer-managed key to the AWS-managed key is not: the provider keeps a key
  ARN the configuration leaves unset, so it plans no change and the table keeps the
  customer key. [The translator's
  documentation](../terraform/README.md#dynamodb-table-encryption) describes the
  mapping.

## Related documentation

- [Migrating from genai-idp-terraform](./terraform-migration.md)
- [Deployment Guide](./deployment.md)
- [IDP CLI](./idp-cli.md)
- [IDP SDK](./idp-sdk.md)
- [How the translator works](../terraform/README.md), for contributors
