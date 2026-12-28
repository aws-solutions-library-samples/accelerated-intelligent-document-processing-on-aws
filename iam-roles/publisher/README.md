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
| `ArtifactsBucket` | Creating the bucket when it is missing, versioning it, applying the `EnforceSSLOnly` bucket policy, `HeadBucket` and `aws s3 sync` listing, and the remote builder's sweep of leftover uploads | `s3:CreateBucket`, `ListBucket`, `PutBucketVersioning`, `GetBucketPolicy`, `PutBucketPolicy`, `ListBucketMultipartUploads` | `<basename>-*` |
| `ArtifactsObjects` | Every upload (`sam package`, `aws s3 sync`, the SDK's own uploads of templates, the image layout, the web UI bundle and the Terraform module), the reads back (`HeadObject`, the Terraform versions index, `ValidateTemplate` by URL), `public` (`PutObjectAcl`), and aborting a failed multipart upload | `s3:GetObject`, `PutObject`, `PutObjectAcl`, `AbortMultipartUpload` | `<basename>-*/*` |
| `ValidateTemplates` | Validating the packaged templates, and the `--headless` and `--govcloud` variants | `cloudformation:ValidateTemplate` | `*` |
| `ArtifactsBucketKey` (only with `ArtifactsBucketKmsKeyArn`) | Uploading to and reading from a bucket encrypted with a customer managed key | `kms:Decrypt`, `GenerateDataKey`, through S3 only | the key |
| `PushToYourRepository` (only with `EcrRepositoryArn`) | `--ecr-repository`: the byte-preserving push over the ECR API | `ecr:BatchCheckLayerAvailability`, `InitiateLayerUpload`, `UploadLayerPart`, `CompleteLayerUpload`, `PutImage`, `ListImages`, `DescribeImages` | the repository |
| `RemoteBuilder*` (with `RemoteArm64Builder=enabled`, the default) | The remote arm64 builder: creating, reusing and deleting its CodeBuild project and log group, starting, watching and stopping its builds, reading their logs, deleting their staged objects, and passing the builder's service role (below) to CodeBuild | `codebuild:` on the project; `iam:PassRole` of that one role, to CodeBuild only; `logs:` on `/aws/codebuild/<name>`; `s3:DeleteObject` on `idp-remote-arm64-builds/*` | named resources only |

**The publisher role holds no IAM write.** A role that may create or edit roles can
give itself any permission (it creates a role with more, then assumes it or runs a
build as it), so the remote arm64 builder's service role is created by this
template, not by the publish, with fixed policies:

| Builder role statement | Actions | Resource |
|---|---|---|
| `WriteOwnLogGroup` | `logs:CreateLogStream`, `PutLogEvents` | `/aws/codebuild/<name>` |
| `ReadBuildInput`, `WriteBuildOutput` | `s3:GetObject` on inputs, `s3:PutObject` on outputs | `<basename>-*/idp-remote-arm64-builds/*/input/*` and `.../output/*` |
| `UseTheBucketKeyThroughS3` (only with `ArtifactsBucketKmsKeyArn`) | `kms:Decrypt`, `GenerateDataKey`, through S3 only | the key |
| `SignInToTheRegistry`, `PullFromYourMirrors` (only with `RemoteArm64BuilderMirrorRepositoryArns`) | `ecr:GetAuthorizationToken` (it takes no resource); `ecr:BatchGetImage`, `GetDownloadUrlForLayer`, `BatchCheckLayerAvailability`, `BatchImportUpstreamImage`, `CreateRepository` (the last two for a pull-through cache's first pull) | the mirror repositories |

Only the builder's own CodeBuild project in this account, in any Region, may assume it
(`aws:SourceAccount`, `aws:SourceArn`). Tell the publish to use it with
`IDP_REMOTE_ARM64_ROLE_ARN` (the `RemoteBuilderRoleArn` output): the publish then
makes no IAM call, and `delete` leaves the role to this stack. Without the
variable the publish tries to create its own role and is refused.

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
  basename in every Region, because the publisher appends the Region (the grants
  are `<basename>-*`, so they also cover any other bucket whose name starts with
  `<basename>-`). One stack covers one basename. To publish to two, deploy the
  template once per basename and publish to each with that stack's roles; the two
  stacks may keep the same `RemoteArm64BuilderName`, since each publisher may pass
  only its own builder role and the project takes the role of the publish that
  last used it. A single publish command that writes to two basenames, as the
  project's own `scripts/aws-release.sh` does, cannot run under one of these roles.
- `ArtifactsBucketKmsKeyArn`: the bucket's customer managed default key, if it has one.
  A key belongs to one Region, so this covers that Region's bucket; buckets of the
  basename in other Regions must use SSE-S3 or the AWS managed key, or need a stack
  of their own.
  The key's own policy must also let this role use it (a key policy that delegates to
  IAM, as the default one does, is enough).
- `EcrRepositoryArn`: the repository `--ecr-repository` pushes to.
- `RemoteArm64Builder` and `RemoteArm64BuilderName`: whether to create the builder's
  role and grant its project, and `IDP_REMOTE_ARM64_BUILDER_NAME` if you set it.
- `RemoteArm64BuilderMirrorRepositoryArns`: the private ECR repositories a
  `--registry-mirror` points the build at (wildcards allowed), if any.
- `RemoteArm64BuilderBoundaryArn`: a permissions boundary for the builder's role,
  if your account requires one on every role.
- `PermissionsBoundaryArn`: a boundary for this role itself.

The role's maximum session is 12 hours, for a principal that may use it: a
publish that builds the remote images, or a release of four Regions, can
outlast an hour. Assuming it from another role's session (an EC2 instance
profile, a CI runner's role) is role chaining, which AWS caps at one hour
whatever the role allows, so use `duration_seconds = 3600` there; a profile with
`credential_source` or `source_profile` renews the credentials as they expire,
so a longer publish still completes.

Then publish with its credentials, telling the publish to use the builder role
this template created (without it, the publish would try to create its own and
be refused, since this role holds no IAM write), for example with a named
profile:

```ini
[profile idp-publisher]
role_arn = arn:aws:iam::<account>:role/<the PublisherRoleArn output>
source_profile = default
duration_seconds = 3600
```

```bash
export IDP_REMOTE_ARM64_ROLE_ARN=<the RemoteBuilderRoleArn output>
AWS_PROFILE=idp-publisher idp-cli publish --source-dir . --region us-east-1
```

## How it is kept in step with the code

`scripts/tests/test_publisher_role.py` reads every AWS call the publish path makes
(the publisher, the SDK's publish operations, the ECR push, the bucket-security
helpers and the remote arm64 builder), maps each to its IAM action, adds the actions
that the publish's subprocesses (`sam package`, `aws s3 sync`) and AWS services
acting on its behalf need, and fails in both directions: when the code calls
something this template does not grant, and when the template grants something
nothing calls. The builder's IAM calls (creating and re-permissioning its own role)
are the one set it excludes by name, because with the role this template creates
the publish makes none of them, which the builder's unit tests assert by recording
every IAM call. It also fails on any statement with `Resource: "*"` other than
`ValidateTemplates`, on any IAM action but `iam:PassRole`, and when the builder role
this template creates grants anything other than what the builder would grant a
role of its own. `scripts/tests/test_iam_privilege_escalation.py`, the repository's
gate on IAM-mutating actions, covers this template too, with no exemption.
