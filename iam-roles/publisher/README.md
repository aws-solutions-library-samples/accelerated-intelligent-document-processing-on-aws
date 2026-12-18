Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Accelerator publisher role

`IDP-Publisher-Role.yaml` is an optional CloudFormation template for a least-privilege
IAM role that can **publish** the IDP Accelerator from source with `idp-cli publish`
(or `python3 publish.py`), and nothing else. Publishing builds the release's artifacts
and uploads them to an S3 bucket; it does not deploy a stack. Deploying is a separate
permission set, in [`../cloudformation-management/`](../cloudformation-management/README.md).

Use it when the identity that publishes should not be an administrator: a CI runner, a
release host, or a developer who publishes into a shared account.

## What it grants

Each statement corresponds to one thing the publish does. Nothing is granted on
`Resource: "*"` except `cloudformation:ValidateTemplate`, which supports no
resource-level permission and changes nothing.

| Statement | Used by | Actions | Resource |
|---|---|---|---|
| `ArtifactsBucket` | Creating the bucket when it is missing, versioning it, applying the `EnforceSSLOnly` bucket policy, `HeadBucket` and `aws s3 sync` listing, the remote builder reading the bucket's encryption and sweeping leftover uploads | `s3:CreateBucket`, `ListBucket`, `PutBucketVersioning`, `GetBucketPolicy`, `PutBucketPolicy`, `GetEncryptionConfiguration`, `ListBucketMultipartUploads` | `<basename>-*` |
| `ArtifactsObjects` | Every upload (`sam package`, `aws s3 sync`, the SDK's own uploads of templates, the image layout, the web UI bundle and the Terraform module), the reads back (`HeadObject`, the Terraform versions index, `ValidateTemplate` by URL), `public` (`PutObjectAcl`), and aborting a failed multipart upload | `s3:GetObject`, `PutObject`, `PutObjectAcl`, `AbortMultipartUpload` | `<basename>-*/*` |
| `ValidateTemplates` | Validating the packaged templates, and the `--headless` and `--govcloud` variants | `cloudformation:ValidateTemplate` | `*` |
| `ArtifactsBucketKey` (only with `ArtifactsBucketKmsKeyArn`) | Uploading to and reading from a bucket encrypted with a customer managed key | `kms:Decrypt`, `GenerateDataKey`, through S3 only | the key |
| `PushToYourRepository` (only with `EcrRepositoryArn`) | `--ecr-repository`: the byte-preserving push over the ECR API | `ecr:BatchCheckLayerAvailability`, `InitiateLayerUpload`, `UploadLayerPart`, `CompleteLayerUpload`, `PutImage`, `ListImages`, `DescribeImages` | the repository |
| `RemoteBuilder*` (with `RemoteArm64Builder=enabled`, the default) | The remote arm64 builder: creating, reusing and deleting its CodeBuild project, IAM role and log group, starting, watching and stopping its builds, reading their logs, and deleting their staged objects | `codebuild:` on the project; `iam:` on `<name>-*` (create and boundary limited to `RemoteArm64BuilderBoundaryArn` when given; pass only to CodeBuild); `logs:` on `/aws/codebuild/<name>`; `s3:DeleteObject` on `idp-remote-arm64-builds/*`; `kms:DescribeKey` on the bucket key | named resources only |

`sts:GetCallerIdentity`, which the publish calls to learn the account, needs no
permission. The publish also needs nothing in the deployed stacks' services: it builds
no Lambda function, table or stack.

What the remote arm64 builder is, when the publish uses it, and what its own CodeBuild
role may do are in [Deployment](../../docs/deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder).
If you publish with `--remote-arm64-builder never` or `IDP_SKIP_DOCKERFILE_IMAGES=1`,
deploy with `RemoteArm64Builder=disabled`.

## Deploying it

```bash
aws cloudformation deploy \
  --template-file iam-roles/publisher/IDP-Publisher-Role.yaml \
  --stack-name idp-publisher-role \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides TrustedPrincipalArn=arn:aws:iam::<account>:role/<who-publishes>
```

Parameters, all optional except `TrustedPrincipalArn`:

- `ArtifactsBucketBasename`: the `--bucket-basename` you publish with. Empty means
  `idp-cli`'s default, `idp-accelerator-artifacts-<account>`. The role covers that
  basename in every Region, because the publisher appends the Region.
- `ArtifactsBucketKmsKeyArn`: the bucket's customer managed default key, if it has one.
  The key's own policy must also let this role use it (a key policy that delegates to
  IAM, as the default one does, is enough).
- `EcrRepositoryArn`: the repository `--ecr-repository` pushes to.
- `RemoteArm64Builder`, `RemoteArm64BuilderName` and `RemoteArm64BuilderBoundaryArn`:
  match `IDP_REMOTE_ARM64_BUILDER_NAME` and `IDP_REMOTE_ARM64_PERMISSIONS_BOUNDARY` if
  you set them.
- `PermissionsBoundaryArn`: a boundary for this role itself.

The role's maximum session is 12 hours, because a publish that builds the remote
images, or a release that publishes four Regions, can outlast the default hour.

Then publish with its credentials, for example with a named profile:

```ini
[profile idp-publisher]
role_arn = arn:aws:iam::<account>:role/<the PublisherRoleArn output>
source_profile = default
duration_seconds = 43200
```

```bash
AWS_PROFILE=idp-publisher idp-cli publish --source-dir . --region us-east-1
```

## How it is kept in step with the code

`scripts/tests/test_publisher_role.py` reads every AWS call the publish path makes
(the publisher, the SDK's publish operations, the ECR push, the bucket-security
helpers and the remote arm64 builder), maps each to its IAM action, adds the actions
that the publish's subprocesses (`sam package`, `aws s3 sync`) and AWS services
acting on its behalf need, and fails in both directions: when the code calls
something this template does not grant, and when the template grants something
nothing calls. It also fails on any statement with `Resource: "*"` other than
`ValidateTemplates`.
