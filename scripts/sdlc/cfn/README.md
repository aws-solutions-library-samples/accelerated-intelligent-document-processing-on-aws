Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Accelerator SDLC Cloudformation
* This directory contains Cloudformation scripts useful to deploy SDLC infrastructure used during SDLC development.

# Prerequisites
* A Unix like operating system (Linux/Mac/WSL/Xenix/SunOS)

## Installation
* Install the `s3-Sourcecode.yml` cloudformation template.
* Install the `credential-vendor.yml` cloudformation template.
    * Enter the gitlab group name (e.g. `proserve/genaiid/reusable-assets`)
    * Enter the gitlab project name (e.g. `idp-accelerator`)
    * The trust policy names the code.aws.dev runner fleet's jump role
      (`SecondGitLabJumpRoleArn`: the credential vendor's `prod_jump_role`; see the code.aws.dev GitLab docs).
      The live stack (`genaiic-sdlc-credential-vendor`) still also trusts the old
      gitlab.aws.dev project through `GitLabGroupName`/`GitLabProjectName` until that
      trust is removed after the migration.
    * Enter the bucket name created in the last step (e.g. `genaiic-sdlc-source-code-YOUR_AWS_ACCOUNT-YOUR_REGION`)
    * The stack creates two roles: `idp-sdlc-GitLab` for the integration tests and
      the UX test jobs, and the Bedrock-only `idp-sdlc-GitLabReview` for the
      `ai_mr_review` job. The review job starts on `idp-sdlc-GitLab`, like every
      job, and assumes `idp-sdlc-GitLabReview` from it, which the review role's
      trust policy allows. Set the masked project CI variable
      `AI_REVIEW_GITLAB_ROLE_ARN` to the stack's `GitLabReviewRoleArn` output; the
      job refuses to review until it holds that role. Do not set
      `AWS_CREDS_TARGET_ROLE` on the job: the project-level variable of that name
      outranks it.
* Customize the environment variables in your CodePipeline/CodeBuild configuration.
* The deployment will use the new `scripts/sdlc/codebuild_deployment.py` script automatically.
    * This will ensure that an archive is there to install, when 
* Optional: Install the `sdlc-iam-role.yml` for least privilege sdlc operation (coming soon!)
* Install the `codepipeline-s3.yml` cloudformation template.
    * Optional: add the iam role created in the last step (e.g. `arn:aws:iam::YOUR_AWS_ACCOUNT:role/genaiic-sdlc-role`)
    * Be sure to replace the `genaiic-sdlc-source-code-YOUR_AWS_ACCOUNT-YOUR_REGION` with the name of the sourcecode bucket you created.

## A second CI region

The weekly region runs (see `scripts/sdlc/docs/CI_TEST_COVERAGE.md`, "Weekly region
runs") need the per-region half of this setup in each region they test. IAM is
global, so the `sdlc-iam-role.yml` and `credential-vendor.yml` stacks stay in
`us-east-1` and are reused.

1. Deploy `s3-sourcecode.yml` as `genaiic-sdlc-s3-sourcecode` in the region, with
   `BucketName=genaiic-sdlc-sourcecode-<account>-<region>`.
2. Deploy `codepipeline-s3.yml` as `genaiic-sdlc-codepipeline` in the region, with
   the same parameters as the `us-east-1` stack except:
   * `PipelineTriggerRoleName=genaiic-sdlc-pipeline-trigger-role-<region>` (an
     IAM name, so it must not repeat the `us-east-1` stack's);
   * a `TestVpcCidr` that overlaps no other CI region's.

   The template is over CloudFormation's inline size limit, so pass
   `--s3-bucket <the region's source bucket> --s3-prefix cfn-staging`, and remove
   the staged object afterwards. Never stage under `deploy/`: an object there
   triggers the pipeline.
3. Confirm the failure-notification SNS subscription the stack creates.
4. Allow the GitLab role (`idp-sdlc-GitLab`) to `s3:PutObject` to
   `genaiic-sdlc-sourcecode-<account>-<region>/deploy/code.zip`: add the bucket to
   `S3PutObjectPolicy` in `credential-vendor.yml` and update the
   `genaiic-sdlc-credential-vendor` stack in `us-east-1`.
5. Add the region to `REGION_RUN_REGIONS` (`integration_test_deployment.py`) and
   `CI_INFRA_REGIONS` (`codebuild_deployment.py`), then create its weekly schedule
   with `IDP_TEST_REGION=<region>`.

## GovCloud integration test account

Deploy [govcloud-runner.yml](govcloud-runner.yml) in a dedicated test account in
`us-gov-west-1`. It creates the IAM role used by GitLab's managed GovCloud
runners. The first deploy job creates its S3 publishing and staging buckets
and the shared test permissions boundary as needed. Each run creates its own
application and IAM stacks.

Before deploying, confirm that each person who will start the job is on
GitLab's approved GovCloud access list. Obtain the credential vendor's jump-role
account ID from the GovCloud runners guide in your GitLab instance. Enable
access to the preset's Bedrock models in the linked commercial and GovCloud
accounts. See the [GovCloud deployment prerequisites](../../../docs/govcloud-deployment.md#prerequisites).

Set `GOVCLOUD_AWS_PROFILE` to the AWS CLI profile for the target account and set
`GOVCLOUD_VENDOR_ACCOUNT`, `GITLAB_GROUP`, `GITLAB_PROJECT`, and `GITLAB_USERS`
to the vendor account ID, full project namespace, project slug, and
comma-separated GitLab usernames, respectively. Check the account, then deploy.

```bash
aws --profile "$GOVCLOUD_AWS_PROFILE" --region us-gov-west-1 sts get-caller-identity
aws --profile "$GOVCLOUD_AWS_PROFILE" --region us-gov-west-1 cloudformation deploy \
  --stack-name idp-govcloud-ci \
  --template-file scripts/sdlc/cfn/govcloud-runner.yml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameter-overrides \
  "CredentialVendorAccountId=$GOVCLOUD_VENDOR_ACCOUNT" \
  "GitLabGroupPath=$GITLAB_GROUP" \
  "GitLabProjectName=$GITLAB_PROJECT" \
  "GitLabUsers=$GITLAB_USERS"
```

Set `GOVCLOUD_CI_ROLE_ARN` and the `govcloud`-scoped `AWS_CREDS_TARGET_ROLE`
project variable in GitLab to the `RunnerRoleArn` stack output. To check the
role, start `govcloud_deploy` in a fresh pipeline as an allowlisted user and
confirm it passes the runner-credential check in its `before_script`, which
proves the role and its trust. On the current `gov:amd64` runner the job then
fails at the toolchain check in `scripts/setup_build_tools.sh`, because its
image build needs the docker-in-docker service and that runner is not
privileged (see the comment on `.docker_in_docker_service` in
`.gitlab-ci.yml`), so `govcloud_test` and `govcloud_teardown` have nothing to
act on. A full run of the three jobs needs a privileged GovCloud runner; until
then the GovCloud template is tested with
`make transform-deploy-test-govcloud REGION=us-gov-west-1` from a host with
Docker and GovCloud credentials.

For an account with a manually created role of the default name, either import
it into CloudFormation as `RunnerRole` using its `RoleName` as the identifier,
or deploy with a different `RunnerRoleName` and switch both GitLab variables
after ongoing jobs finish. For an import, supply the current trust parameters,
use a copy of the template that matches the existing policies, and remove its
`Outputs` section. Check for drift after import, then run the deployment
command with the complete template to apply policy changes and add the role ARN
output. Deleting the bootstrap stack retains the runner role. To retire it,
disable the GitLab jobs, wait for teardown, and remove the role explicitly.

The application template tags each CI-created KMS key with `idp:stack-name`.
Teardown can describe keys and schedule their deletion only when that tag
matches the GovCloud CI stack naming pattern. For a test stack created before
the tag was added, look up `CustomerManagedEncryptionKey` in CloudFormation
and tag that key with the exact test stack name before running teardown.
