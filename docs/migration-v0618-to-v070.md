---
title: "v0.6.18 → v0.7.0 Migration"
description: "Every function a container image built at publish: the upgrade order with extensions, the pre-flight refusals and their remedies, publishing from source, the deployment service role, and Terraform"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# v0.6.18 → v0.7.0 Migration

In v0.7.0 every Lambda function of the solution is an arm64 container image that
`idp-cli publish` builds, except the inline function that delivers the images
(`ImageBootstrapFunction`, one per stack that has an image repository), and a
deployed stack builds nothing: it contains no AWS
CodeBuild project, no Lambda layer and no web UI build. The publish uploads the images
as one OCI image layout to the artifacts bucket, and the stack's `ImageBootstrap`
resource copies them into an Amazon ECR repository the stack owns before any function
is created. The web UI is built once at publish time, and the stack writes its settings
to a `runtime-config.json` file beside it.

An existing stack on v0.6.14 or any later release upgrades with one ordinary stack
update, from the console or with `idp-cli deploy`, and keeps its configuration versions,
documents, tracking records, test sets, knowledge base and issued MCP credentials. A
stack on v0.5.16 through v0.6.13 needs two updates, first to v0.6.16 and then to
v0.7.0, because its tracking table lacks two indexes that DynamoDB cannot add in one
update ([From v0.6.13 or earlier: two updates](#from-v0613-or-earlier-two-updates)).
What you have to do depends on whether extensions are installed, whether
you publish from source, and whether you deploy with Terraform. This page lists each
case, the reasons an upgrade can be refused and how to resolve each one, and the
names and values that change.

## Before you upgrade

Check each of these that applies to you:

| If you … | Read |
|---|---|
| have any extension installed (PII Anonymization, the Strands Decider, the Test Set Generator, or another) | [Upgrade order](#upgrade-order) |
| run another stack of your own that imports an export of the main stack | [Upgrade order](#upgrade-order) |
| want to know before you start whether the update will be refused | [Check the upgrade first](#check-the-upgrade-first) |
| publish the solution from source with `idp-cli publish` or `--from-code` | [Publishing from source](#publishing-from-source) |
| deploy or update stacks with the example deployment service role | [The deployment service role](#the-deployment-service-role) |
| pass `LambdaArchitecture` or `LambdaWebAdapterLayerArn` in a parameter file | [arm64 only](#arm64-only) |
| deploy with `DeployInVPC` in subnets with no NAT route | [Deployments in a VPC](#deployments-in-a-vpc) |
| want the stack to use an ECR repository you own | [Using your own image repository](#using-your-own-image-repository) |
| have automation, alarms or policies that name the stack's functions, custom resources or layer outputs | [What changes name or value](#what-changes-name-or-value) |
| deploy with `idp-cli deploy --headless` or `--govcloud` without `--from-code` | [Headless and GovCloud deployments with an older idp-cli](#headless-and-govcloud-deployments-with-an-older-idp-cli) |
| deploy with Terraform or OpenTofu | [Terraform](#terraform) |

## Upgrade order

**With no extension installed and no stack of your own importing a main-stack export,**
update the main stack to the v0.7.0 template. Nothing else is needed.

**With extensions installed, update every extension first, then the main stack.** An
extension of v0.6.18 or earlier imports one or more of three exports of the main stack
whose value
v0.7.0 changes (`<StackName>-RegisterFeatureFunctionArn`,
`-RegisterFeatureHooksFunctionArn` and `-ApplyFeatureConfigPresetFunctionArn`), and
CloudFormation cannot change an export while another stack imports it. The v0.7.0
extensions import none of them and work against a v0.6.18 main stack as well as a v0.7.0
one, so:

1. Update each installed extension to v0.7.0, from its page in the web UI (**Update**)
   or by updating its stack (`<StackName>-feature-<id>`) with the extension's v0.7.0
   template. The extension's own upgrade neutraliser keeps its previous release's
   uninstall from running during that update, so the extension stays registered and its
   configuration preset is kept.
2. Update the main stack.

If the main stack is updated first, its update is refused by `ImageBootstrapPreflight`,
which runs before every function and custom resource except the image bootstrap's own
function and the key check, within a few minutes, naming each stack that still imports a
changing export, and it rolls back with nothing changed. If the main stack's update
fails later and rolls back after the extensions were updated, the extensions keep
working against the v0.6.18 main stack.

**A stack of your own that imports one of those exports** has no v0.7.0 version to update
to, so change it yourself before the main stack's update: replace each such
`Fn::ImportValue` with the ARN the export takes after the upgrade,
`arn:<partition>:lambda:<region>:<account>:function:<StackName>-fp-register-feature`
(or `-fp-register-feature-hooks`, `-fp-apply-feature-config-preset`). Do not copy the
value `aws cloudformation list-exports` shows today: it names a v0.6.18 function the
upgrade deletes.

**A stack of your own that imports `<StackName>-DmnEngineFunctionArn`** (an export of
the workflows stack, present with `EnableWorkflows=true`) must remove that import before
the main stack's update, and read the export again afterwards: the DMN engine function
becomes an image, which replaces it, and its `live` alias, whose ARN is the export's
value, is replaced with it, so the export changes value. While any stack imports it,
`idp-cli upgrade check` reports it and `ImageBootstrapPreflight` refuses the update at
its start, as for the three exports above, and the update rolls back with nothing
changed.

**The Test Set Generator on a main stack older than v0.6.14.** The v0.7.0 Test Set
Generator imports `<StackName>-ConfigurationBucketName`, which main stacks before v0.6.14
do not export. On such a stack, upgrade the main stack to v0.6.18 first and then follow
the order above, or uninstall the extension before the upgrade and install it again
afterwards.

**Use the published template.** Upgrade with the v0.7.0 template, never with a template
downloaded from the deployed stack: CloudFormation's `GetTemplate` returns every
non-ASCII character as `?`, so resubmitting it would rewrite stored values that
contained one.

[Upgrading from a release whose functions were zip files](./deployment.md#upgrading-from-a-release-whose-functions-were-zip-files)
describes what the update does in more detail, including the neutraliser.

### From v0.6.13 or earlier: two updates

The stack's `TrackingTable` gained the `TypeDateIndexV2` index in v0.6.14 and the
`AttributeLookupIndex` index in v0.6.17. DynamoDB creates or deletes at most one global
secondary index of a table in one update, so an update from v0.6.13 or earlier straight to
v0.7.0 cannot add both. It is refused before the table changes (see below), and the stack
rolls back as it was. Update in two steps instead:

1. Update the stack to v0.6.16 with its published template,
   `https://s3.<region>.amazonaws.com/aws-ml-blog-<region>/artifacts/genai-idp/idp-main_0.6.16.yaml`
   (in `ca-central-1`, the bucket is `aws-bigdata-blog-replica-ca-central-1`). It adds
   `TypeDateIndexV2` only. Follow the migration pages of the releases this step crosses,
   for example [v0.5 to v0.6](./migration-v05-to-v06.md) from a v0.5 stack and
   [v0.6.12 to v0.6.13](./migration-v0612-to-v0613.md) from v0.6.12 or earlier; measured
   from v0.5.16 and from v0.6.8, the step completed in 37 and 22 minutes and the stack
   processed documents afterwards. Before the next step, wait until the table and every
   index are `ACTIVE` (`aws dynamodb describe-table`), because CloudFormation reports
   the update complete before DynamoDB has finished building the index. From v0.6.14 or
   earlier this step also modifies the pattern stack's image repository; if the pattern
   functions then fail with `Lambda does not have permission to access the provided
   code artifact`, see
   [Pattern functions cannot pull their image after a v0.6.x update](./troubleshooting.md#pattern-functions-cannot-pull-their-image-after-a-v06x-update).
2. Update it to v0.7.0 as described above. This adds `AttributeLookupIndex` only.

The direct update is refused before the table changes, in one of two places:

- **`idp-cli upgrade check` and `idp-cli deploy`** refuse it before anything is
  submitted. They compare each table's live indexes with the template's and print, on
  one line:

  ```text
  ✗ the update would create 2 global secondary indexes (AttributeLookupIndex, TypeDateIndexV2)
  on TrackingTable (<StackName>-TrackingTable-<suffix>), and DynamoDB allows one index creation
  or deletion per table update, so CloudFormation would fail the update at that table and roll
  it back. Update the stack to release 0.6.16
  (https://s3.<region>.amazonaws.com/aws-ml-blog-<region>/artifacts/genai-idp/idp-main_0.6.16.yaml)
  first, each of which adds one index, then to this release.
  ```

  For a release the project did not publish in the stack's Region (0.5.16 was never
  published in ca-central-1), the parenthesis says `(the project publishes no
  template of <release> in <region>: publish <release> yourself with idp-cli
  publish)` instead.
- **A console update, or any other direct CloudFormation update**, is refused by the
  template itself. `ImageBootstrapPreflight` reads the live `TrackingTable` with
  `DescribeTable` before CloudFormation updates the table, because `TrackingTable` waits
  for it. If the table lacks more than one of the indexes the template declares, the
  update fails within the first minutes (measured from v0.6.13 in `us-west-2`: the
  refusal 79 seconds after the update started, and the rollback complete at 127
  seconds). The stack events show this reason on `ImageBootstrapPreflight`, after
  CloudFormation's own `Received response status [FAILED] from custom resource. Message
  returned:` prefix, with the stack's own table name and Region:

  ```text
  BootstrapError: This stack predates 0.6.14 (its TrackingTable, <StackName>-TrackingTable-<suffix>,
  lacks 2 of the indexes this release declares: TypeDateIndexV2, AttributeLookupIndex),
  and DynamoDB adds only one index per update. Upgrade to 0.6.16 using
  https://s3.<region>.amazonaws.com/aws-ml-blog-<region>/artifacts/genai-idp/idp-main_0.6.16.yaml
  first, then to this release. See
  https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/migration-v0618-to-v070/#from-v0613-or-earlier-two-updates.
  Nothing was changed.
  ```

  The message is one line in the stack events, ending with the log stream of the
  preflight's function in parentheses. In `ca-central-1` the URL's bucket is
  `aws-bigdata-blog-replica-ca-central-1`. In a Region where the project publishes no
  template, it says `Upgrade to 0.6.16 (the project publishes no template in <region>:
  publish 0.6.16 yourself with idp-cli publish) first` instead of giving a URL. A stack
  whose table has none of the indexes (v0.5.0 or earlier) is told `This stack predates
  0.5.1` and `Upgrade to 0.5.16 and then to 0.6.16, with their templates, first`,
  because the step to v0.6.16 would itself add two; v0.5.16 has no published template
  in `ca-central-1`. If the table cannot be read, the update is refused too, with a
  reason starting `BootstrapError: Could not read the indexes of this stack's
  TrackingTable`. With `DeployInVPC`, the subnets need a route to DynamoDB, for example
  its gateway endpoint. The update then rolls back. The table and its data are
  unchanged, because the update stopped before it reached them. From v0.6.8 or
  earlier, if the update turned on the time to live that v0.6.9 added to the
  concurrency table before the refusal, the rollback can take half an hour or more,
  because DynamoDB accepts turning it off again only some time later. Whether the
  refusal comes first from such a release has not been measured.

Under Terraform the check does nothing, because the provider adds the indexes one at a
time.

## Check the upgrade first

```bash
idp-cli upgrade check --stack-name <your-stack> --template-url <the v0.7.0 template URL>
```

It reports the deployed and target releases, the previous-release functions the update
will shim, and every reason the update would be refused, and exits non-zero if there is
one. It changes nothing. Without `--template-url` (or `--template-path`) it runs only the
checks that need no template: the stack's state, its release, and any function still
carrying the upgrade shim. `idp-cli deploy` runs the same check before it updates an
existing stack and submits nothing when the check refuses. A console update has no such
step, but the stack's own preflight refuses the export case, the image repository case
and the tracking-table index case below before any other function is replaced and
before the tracking table is updated.

### Reasons an upgrade is refused, and what to do

| Refusal | Reported by | What to do |
|---|---|---|
| The stack is in a state an update cannot start from | `upgrade check`, CloudFormation | Bring it to `CREATE_COMPLETE`, `UPDATE_COMPLETE`, `UPDATE_ROLLBACK_COMPLETE`, `IMPORT_COMPLETE` or `IMPORT_ROLLBACK_COMPLETE` first; for `UPDATE_ROLLBACK_FAILED`, continue the rollback from the console. |
| The deployed release is older than v0.5.16 | `upgrade check` | Update through releases that each add at most one tracking-table index: from v0.5.1 or later to v0.6.16, from v0.5.0 or earlier to v0.5.16 and then v0.6.16; then to v0.7.0 ([From v0.6.13 or earlier: two updates](#from-v0613-or-earlier-two-updates)). |
| The update would create or delete more than one global secondary index of a table (a stack on v0.6.13 or earlier, whose `TrackingTable` lacks two of v0.7.0's indexes) | `upgrade check`; for the tracking table, also `ImageBootstrapPreflight`, before the table is updated; for any other table, CloudFormation fails the update at that table and rolls back | Update to v0.6.16 first, then to v0.7.0 ([From v0.6.13 or earlier: two updates](#from-v0613-or-earlier-two-updates)). |
| An extension stack imports a changing export | `upgrade check`, `ImageBootstrapPreflight` | Update that extension to v0.7.0 first, then the main stack ([Upgrade order](#upgrade-order)). |
| Another stack imports one of the three feature platform exports | `upgrade check`, `ImageBootstrapPreflight` | Replace its import with the function's fixed-name ARN ([Upgrade order](#upgrade-order)). |
| Another stack imports `DmnEngineFunctionArn` | `upgrade check`, `ImageBootstrapPreflight` | Remove the import before the update, and read the export again afterwards ([Upgrade order](#upgrade-order)). |
| Functions still carry the upgrade shim from an earlier upgrade whose rollback did not remove it | `upgrade check` | Run `idp-cli upgrade restore-shims --stack-name <your-stack>` ([After a failed upgrade](#after-a-failed-upgrade)). |
| A previous-release function already has five layers | `upgrade check`; otherwise the neutraliser fails the update, which rolls back | Remove a layer you added to that function, then upgrade. |
| A previous-release function has a code signing configuration that enforces signatures | `upgrade check`; otherwise the neutraliser fails the update, which rolls back | Set that configuration's policy to `Warn` for the upgrade. |
| A previous-release function's handler, once encoded for the shim, would be longer than Lambda's 128 characters | the neutraliser only (not `upgrade check`); it fails the update, which rolls back | None from the stack side: the functions of the supported releases are not expected to reach this. If an upgrade is refused for it, report it as an issue. |
| `ExternalImageRepositoryUri` names the v0.6.18 pattern stack's image repository | `ImageBootstrapPreflight` | Push the images to a repository of your own with `idp-cli publish --ecr-repository`, or leave the parameter empty ([Using your own image repository](#using-your-own-image-repository)). |
| `CustomerManagedKmsKeyArn` is set on a stack that was created with its own key | `CustomerManagedKmsKeyCheckG2` (the image bootstrap's function, in its key-check mode) | Update with the parameter empty. The key is fixed when a stack is created; to use your own key, deploy a new stack. |
| `CustomerManagedKmsKeyArn` is empty, or names a different key, on a stack that was created with a key you supplied | `CustomerManagedKmsKeyCheckG2` | Update with the value the stack was created with. To use a different key, deploy a new stack. |

A refusal from `ImageBootstrapPreflight` happens before any function other than the image
bootstrap's, and any custom resource other than the key check, is created or updated, and the update rolls back with nothing changed; a refusal
from the key check happens before anything that uses the key is changed. A refusal from
the neutraliser happens at the end of the update phase, and the rollback restores every
function's handler and layers (the shim never changes a function's code).

The key check is a renamed resource, so this update creates it rather than updating
it, and it has no previous value to compare with. On a stack created with a key you
supplied, it reads the key the stack's tracking table is encrypted with instead, and
refuses an empty value or a different key as a later update would; if it cannot read
that key (for example, because a policy denies `dynamodb:DescribeTable` on the table),
it refuses the update too.

### After a failed upgrade

If a rollback cannot restore a main-stack function, the neutraliser sends an alert to
the stack's alerts topic naming each function it could not restore, and
`idp-cli upgrade check` and `idp-cli deploy` refuse while any function of the main stack
or its nested stacks still carries the shim. The alert covers a restore that failed; a
neutraliser that fails before it reaches the restores sends none, so do not rely on the
alert alone. CloudFormation shows nothing either way: the stack still reaches
`UPDATE_ROLLBACK_COMPLETE`. While a function carries the shim, CloudFormation's Deletes
to it are answered without acting (except for the few old resources whose Delete the
shim passes through), so remove it before anything else:

```bash
idp-cli upgrade restore-shims --stack-name <your-stack>
```

It lists the functions that carry the shim, asks for confirmation (`--yes` skips it),
restores each one's original handler and layers, and exits non-zero if any restore did
not complete.

A rollback does not return the stack-managed configuration profiles to their previous
content. The update saves v0.7.0's version of the `default` profile, of every other
stack-managed profile and of the schema as a new published revision, and the rollback
leaves that revision in place, because the previous release's configuration resource is
not run again. Each profile keeps its earlier revisions, and profiles you created are
not touched. To return a stack-managed profile to exactly what it held before the
upgrade, publish its previous revision again in the configuration editor.

These commands see only the main stack and its nested stacks. An extension stack has
its own neutraliser, which also undoes its shim on rollback but sends no alert, and
neither command reads an extension's functions. After a failed extension update, check
that no function of the extension stack still lists a layer named
`<extension stack name>-idp-upgrade-shim` and has a handler starting with
`idp_upgrade_shim.`. If one does, restore it by hand with
`aws lambda update-function-configuration`: remove that layer, and set the handler back
to the original, which the shim's handler name encodes after `idp_upgrade_shim.h_`
(`_d` stands for `.`, `_s` for `/`, `_m` for `-` and `__` for `_`, so
`idp_upgrade_shim.h_index_dhandler` is `index.handler`).

The upgrade to v0.7.0 changes the encryption of the feature platform's
installed-features table (`InstalledFeaturesTable`) to an AWS KMS key, and DynamoDB
limits how many times a table's encryption can change in a day. A successful upgrade
uses one change, but each attempt that rolls back uses two: one for the update and one
for the rollback. After two rolled-back attempts, DynamoDB can refuse a further attempt
for up to six hours, and the update then rolls back again with a message that encryption
mode changes are limited. If that happens, wait until the time the message names, then
retry the upgrade.

## CodeBuild log groups of earlier releases

Until v0.6.15 the web UI build, the pattern image build and the multi-document
discovery image build wrote their logs to log groups that CodeBuild creates itself,
named `/aws/codebuild/<project name>`. CloudFormation does not own those groups, so
they survive every later update and a stack delete. From v0.6.15 those three builds
log to groups the stack declares, which the upgrade to v0.7.0 removes with the
projects. So the main stack has such groups only if it ran a build while it was on
v0.6.14 or earlier. The `idp-data-generator` extension's build never had a group of
its own, so every installation of that extension up to v0.6.18 has one.

The upgrade deletes two of the main stack's, at the end of its update phase, once
every other resource has updated:

- `/aws/codebuild/<stack>-webui-build`, the web UI build's;
- `/aws/codebuild/<stack>-PATTERNSTACK-<suffix>-docker-build`, the pattern image
  build's.

It finds each by the physical name of the stack's own build project, so it deletes no
group of another stack. The neutraliser's role may delete only groups with those two
names. A group it cannot delete does not stop the upgrade: the
neutraliser logs its name, with `to delete by hand`, in its own log group.

It does **not** delete the multi-document discovery build's group, or the
`idp-data-generator` extension's, which is of the same kind. Those projects had
no name of their own, so CloudFormation named them `DockerBuildProject-<random>`, and
an account can hold many groups of that shape from other stacks and other products.
No IAM pattern can tie such a group to one stack, so a role that could delete it could
delete the others too. Delete it yourself after the upgrade. Its name is the project's
physical id, which the nested stack's events still carry after the project is gone:

```bash
# The multi-document discovery nested stack of <your-stack>
NESTED=$(aws cloudformation describe-stack-resource --stack-name <your-stack> \
  --logical-resource-id MULTIDOCDISCOVERYSTACK \
  --query StackResourceDetail.PhysicalResourceId --output text)
PROJECT=$(aws cloudformation describe-stack-events --stack-name "$NESTED" \
  --query "StackEvents[?LogicalResourceId=='DockerBuildProject'].PhysicalResourceId | [0]" \
  --output text)
aws logs delete-log-group --log-group-name "/aws/codebuild/$PROJECT"
```

For the `idp-data-generator` extension, run the last two commands with the extension
stack's name in place of `$NESTED`, after updating the extension. The main stack's
neutraliser also names the multi-document group for deleting by hand (`delete by
hand` in the custom resource's reason, `to delete by hand` in its log), but only
after it has checked with `DescribeLogGroups` that the group exists; a stack that
never ran that build without a log group of its own has none, and then the group
is not named. If the check itself fails, the name is given with the reason the check
failed, under `delete by hand if it exists (not checked)` in the reason and as a group
whose existence was not checked in the log. If the delete answers
`ResourceNotFoundException`, there is nothing to remove.

## Publishing from source

Publishing now builds every container image and the web UI on the publishing host, so
`idp-cli publish`, `idp-cli deploy --from-code` and `publish.py` need **Docker** with a
reachable daemon and the **buildx** plugin, a docker-container builder named
`idp-publish` running BuildKit 0.13 or later (created when it is missing), and
**Node.js 26** or later with npm, in addition to `aws`, `sam`, `uv` and Python 3.12. Run
`make check-build-tools` to see what your host lacks; `make setup` installs the buildx
plugin for your user and creates the builder. Deploying a published template needs none
of these. See [Dependencies](./deployment.md#dependencies).

The publishing host need not be arm64. Almost every image only stacks files and builds
for arm64 on an x86_64 host without emulation. The two images whose build runs arm64
commands are the Strands Decider image and the Test Set Generator's container. On an
x86_64 host the decider image, and the generator's unless QEMU is registered for
arm64, are built by the **remote arm64 builder**, an AWS CodeBuild arm64 build that the
publish creates on first use (a project, its role and its log group, kept for later
publishes) and runs in the account it publishes to, only while it builds those
images. Nothing is added to the stack you deploy. That needs CodeBuild, CloudWatch Logs,
S3 staging and IAM permissions in the publishing account. To publish without them, set
`IDP_SKIP_DOCKERFILE_IMAGES=1`, which leaves out those two images and the two extensions
that use them. See
[Images whose build runs arm64 code](./deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder).

**A least-privilege publisher role.**
[`iam-roles/publisher/IDP-Publisher-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/IDP-Publisher-Role.yaml)
(see its [README](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/publisher/README.md))
holds what a publish calls and no action that creates or changes an IAM permission. It
also creates the remote builder's service role with fixed policies; set
`IDP_REMOTE_ARM64_ROLE_ARN` to that role's ARN and the publish makes no IAM call; the
identity publishing still needs `iam:PassRole` of that role to CodeBuild.

**Bucket size.** Each Region's artifacts bucket holds the release's image layout under
`<prefix>/<version>/images/`, about 5 GB for a release that includes the Strands Decider
(about 2.7 GB) and the Test Set Generator (about 0.6 GB). A re-publish of the same
checkout uploads no image data, and a blob a later publish of the same version no longer
uses is not deleted. See
[What the publish uploads for the images](./deployment.md#what-the-publish-uploads-for-the-images).

## The deployment service role

The example deployment service role,
[`iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/IDP-Cloudformation-Service-Role.yaml),
no longer grants `codebuild:*`. It keeps the CodeBuild project lifecycle actions (create,
update, read, delete and the webhook actions) that deleting, rolling back or redeploying a
v0.6.18 or earlier stack's projects needs, because the upgrade deletes those projects,
and no action that starts a build. **Redeploy the role from
v0.7.0 before you upgrade a stack with it.** A role of your own needs the same: no
CodeBuild permission for a new v0.7.0 stack, and the project lifecycle actions for an
upgrade.

## arm64 only

Every function is arm64. `LambdaArchitecture` is still a parameter, so that existing
parameter files keep working, but it is ignored: `x86_64` is accepted and changes nothing.
`LambdaWebAdapterLayerArn` is ignored in the same way, because the chat streaming
function's Lambda Web Adapter is part of its image. Both parameters will be removed in a
later release; drop them from your parameter files.

## Deployments in a VPC

With `DeployInVPC`, the image bootstrap and the Web UI deployer run in the VPC's private
subnets, and the bootstrap runs before any other function of the stack. Without a NAT
route it needs the S3 gateway endpoint and the `ecr.api`, `cloudformation` and `lambda`
interface endpoints, and `kms` when `CustomerManagedKmsKeyArn` is set, before the create
or update starts; without them it fails at `ImageBootstrapPreflight` or `ImageBootstrap`.
Lambda pulls each function's image itself, outside the VPC, so no `ecr.dkr` endpoint is
needed for that, and no stack needs a `codebuild` endpoint any more. On an upgrade of a
stack created with `CustomerManagedKmsKeyArn` set, the key check also reads the key the
stack's tracking table is encrypted with, through the DynamoDB gateway endpoint the
stack's functions already use. `scripts/create_vpc_endpoints.sh` creates all of these
and needs no stack, so it can run before the update; the endpoint template
`scripts/vpc-endpoints.yaml` creates them too but is deployed only after the stack
exists. Neither creates a `codebuild` or `ecr.dkr` endpoint any more, and a v0.7.0 stack
uses neither. See
[Endpoints the stack needs before it is created](./deployment-private-network.md#endpoints-the-stack-needs-before-it-is-created)
and [VPC Secured Mode](./vpc-secured-mode.md).

## Using your own image repository

By default the stack creates its own repository, `ImageRepository`, and fills it. To use
an ECR repository you own instead, publish with `idp-cli publish --ecr-repository <uri>`
and deploy with `idp-cli deploy --ecr-repository <the same uri>`, which sets
`ExternalImageRepositoryUri`. The stack then creates no repository, and `ImageBootstrap`
only checks that every image of the release is in yours, failing with the missing ones
named. Before you set it:

- The repository must be in the stack's Region, and its policy must let the stack's
  account's Lambda functions pull (`ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer`);
  for a repository in another account, it must also let the stack's account call
  `ecr:DescribeImages` and `ecr:ListImages`.
- Do not name another stack's own image repository: that stack deletes the images of its
  older releases from it on its next update.
- Do not name the v0.6.18 pattern stack's repository
  (`<stack>-patternstack-...-ecrrepository-...`): the upgrade deletes it with every image
  in it, so the preflight refuses it.
- A publish made with `--ecr-repository` uploads no image blobs to the artifacts bucket,
  so a stack deployed from it without `ExternalImageRepositoryUri` fails at
  `ImageBootstrap`.

An empty value switches an existing stack back to a repository of its own. See
[Pushing the images to a repository you own](./deployment.md#pushing-the-images-to-a-repository-you-own---ecr-repository)
and the `--ecr-repository` options in [IDP CLI](./idp-cli.md).

## What changes name or value

- **Function ARNs.** Every function whose package type changes from zip to image is
  replaced, so it gets a new ARN, and the functions with an explicit name get a new name.
  Update anything outside the stacks that stores a function's ARN or name: your own
  automation, alarms or dashboards built by hand, and IAM policies in other accounts.
  Log groups are separate resources and are kept, with their history.
- **Custom resource logical ids.** Every custom resource whose function is replaced has a
  new logical id ending in `G2` (for example `MergedDashboard` is now
  `MergedDashboardG2`). Automation that names one, for example in
  `aws cloudformation describe-stack-resource`, must use the new id.
  `terraform/translator/renames.yaml` lists every rename.
- **Exports.** The three feature platform function exports and `DmnEngineFunctionArn`
  change value once, as described in [Upgrade order](#upgrade-order).
- **Layer outputs.** The outputs `IDPCommonBaseLayerArn`, `IDPCommonReportingLayerArn`
  and `IDPCommonAgentsLayerArn` are gone, and the update deletes those layer versions. A
  function of yours that already uses one keeps it, but no new function can be given it.
  Install the `idp_common` library into your own function instead.
- **New outputs.** `ImageRepositoryUri` names the stack's image repository and
  `WebUIRuntimeConfigUrl` links the deployed `runtime-config.json`.
- **First invocation.** The first invocation of each function after the update is slower
  once, while Lambda caches the function's new image.
- **Cognito group precedence.** The `Admin`, `Author`, `Reviewer`, `Annotator` and
  `Viewer` groups' precedence values move from 0 to 4 to 1 to 5; `PiiRevealer` keeps 10.
  Their order is the same, and the solution decides roles by group name, not by
  precedence. The update changes the groups in place. The values changed because a
  Terraform deployment cannot give a group a precedence of 0: the Terraform module's
  `Admin` group had none, and Cognito ranks such a group below every other. **Action:**
  only if you created groups of your own in the user pool and ordered them against these
  by precedence: a group of yours at 0 now ranks above `Admin`, and one at 1 to 4 ties
  with or ranks above a different group than before. Renumber yours if that matters to
  your tokens' `cognito:groups` order or `cognito:preferred_role` claim.
- **The installed-features table's encryption key.** With the Feature Platform on, the
  `InstalledFeatures` table is encrypted with the deployment's key (the stack's own, or
  the one `CustomerManagedKmsKeyArn` supplies) instead of the AWS managed DynamoDB key,
  as every other table of the deployment is. The update re-encrypts it in place:
  DynamoDB keeps the table and its items, and the table stays available. A key you
  supplied must already grant DynamoDB its use, as
  [Customer managed KMS key](./customer-managed-kms-key.md) lists, because the other
  tables use it the same way. Every role of the solution that reads the table can use
  the key. During this upgrade only, Feature Platform requests that read the table
  (listing, installing or removing an extension) can be refused for the few seconds
  between the table's switch to the key and the update that grants the Feature
  Platform's two roles its use, and succeed again once the stack update completes.
  **Action:** only if you wrote an extension, or other code, that reads the
  table directly (its name is exported as `<stack>-InstalledFeaturesTableName`): grant
  its role `kms:Decrypt` on the key exported as
  `<stack>-CustomerManagedEncryptionKeyArn`, or its reads are refused after the
  update.
- **The web UI's `X-XSS-Protection` header policy** names `ModeBlock: false`. The header
  is unchanged, `X-XSS-Protection: 0`.

## Headless and GovCloud deployments with an older idp-cli

`idp-cli deploy --headless` and `idp-cli deploy --govcloud` without `--from-code`
download the latest published main template and transform it with the installed
`idp-cli`. Those transforms remove resources by logical id, and v0.7.0 replaced or
renamed many of the resources they name, so **use the v0.7.0 `idp-cli`** for these
commands. Install it from a v0.7.0 checkout with `make setup` (see
[Installation](./idp-cli.md#installation)).

From v0.7.0 on, the main template declares the layout the transforms are written for
(`IdpTransformFormat` in its `Metadata`), and the transforms refuse a template that
declares another, or none, before they write anything, naming the upgrade. So a v0.7.0
`idp-cli` meeting the template of a later release whose transforms differ stops with:

```
✗ Headless transformation failed: the template of release <version> declares transform
format <n>, and this idp-cli reads format 1 only, so its --headless transform would remove
the wrong resources. Upgrade idp-cli to the release of the template ...
```

An `idp-cli` of v0.6.18 or earlier predates that check and transforms the v0.7.0
template without complaint. What it produces is a template CloudFormation does not
accept: its transforms remove resources that the template's `UpgradeNeutraliser` still
lists in its `DependsOn`, and the headless one also leaves resources it does not know
in place, among them the web UI deployer and renamed `G2` custom resources, referring
to resources it removed, such as the Web UI bucket. CloudFormation rejects a template
with unresolved references when the stack is created or updated, so nothing is
deployed. Running the v0.6.18 transforms over the v0.7.0 template offline produces
those references (cfn-lint reports them, `E3005` among others); a create-stack call
with such a template was not run. For `--headless`, the transformed template is
uploaded to your artifacts bucket before the deploy is attempted, so the failed
attempt leaves that one object behind. For `--govcloud`, the v0.6.18 `idp-cli` lints
the result first when cfn-lint is installed, and that lint fails before anything is
uploaded.

An `idp-cli` of v0.6.18 or earlier running a plain `idp-cli deploy` (no transform) deploys
the v0.7.0 template, but it has no `upgrade check` and runs no pre-flight; the stack's own
`ImageBootstrapPreflight` still refuses the export case at the start of the update.

## Extensions read host values from Parameter Store

A v0.7.0 main stack with the Feature Platform publishes the values extensions read, such
as its User Pool, its bucket names and its key, as String parameters at
`/idp/<StackName>/<Name>`, plus `/idp/<StackName>/ContractVersion` (`1`). `<Name>` is the
suffix of the `<StackName>-<Name>` export of the same value, and the exports stay, so an
extension of v0.6.18 or earlier keeps working. The list of names is in the
[developer guide](./feature-platform-developer-guide.md#2-implement-the-host-contract).

- **The v0.7.0 extensions take a `HostValueSource` parameter**, `exports` (the default) or
  `ssm`, and read every host value from the source it names. The default is `exports`
  because a v0.6.18 main stack publishes no parameters and its install links pass no
  value, which is what keeps the upgrade order above working: a v0.7.0 extension updated
  on a v0.6.18 main stack reads its exports.
- **The v0.7.0 installers pass `ssm`.** `idp-feature-cli deploy` does when the host has
  `/idp/<StackName>/ContractVersion`, and the v0.7.0 web UI's **Install** and **Update**
  links do for an extension that accepts it. An extension updated before the main stack
  therefore keeps reading exports until it is next updated after the main stack.
  **Action:** after updating the main stack, have each extension read the parameters, so
  that it no longer holds imports of the main stack's exports. From `idp-cli` 0.7.1 this
  is automatic when the main stack is updated with `idp-cli deploy --wait`: once the main
  stack publishes `ContractVersion`, every extension still on `HostValueSource=exports`
  is applied again with `ssm`, which replaces nothing while the values are equal. After
  an update made in the console, `idp-cli upgrade reapply-extensions --stack-name
  <StackName>` does the same. Updating each extension again from its page, or with
  `idp-feature-cli deploy`, also switches it.
- **The identity running `idp-feature-cli deploy` needs `ssm:GetParameter`** on
  `arn:<partition>:ssm:<region>:<account>:parameter/idp/<StackName>/*`, on a v0.6.18
  main stack as well as a v0.7.0 one, and also when it passes a CloudFormation
  service role with `--role-arn`, because it reads `ContractVersion` itself before it
  installs anything. Without the grant the command stops, naming the permission and
  the identity, and installs nothing; an install that worked with v0.6.18's
  `idp-feature-cli` can stop here. The `PassRolePolicy` of the example CloudFormation
  service role's stack grants it for the stacks that role may deploy; a stack of that
  template deployed earlier gets it by a stack update with this release's template,
  which adds the statement to the existing policy. **Action:**
  add the grant to each identity that runs `idp-feature-cli deploy`, including CI
  roles.
- **The principal CloudFormation creates the extension as needs `ssm:GetParameters`**
  on the same ARN, because CloudFormation resolves the values with its credentials:
  the service role passed with `--role-arn`, or else the identity itself. The example
  CloudFormation service role grants it. **Action:** if you install extensions with a
  service role of your own, or with none, add the grant.
- ⚠️ **CloudFormation does not stop a main-stack update that changes a value an
  extension reads from Parameter Store; `idp-cli` does.** An imported export cannot
  change value, so CloudFormation refused such an update; a parameter can, and the
  extension keeps the value it resolved until an update changes the text carrying the
  reference, which resubmitting its template unchanged does not do. `idp-cli deploy` (CloudFormation or `--terraform`) and
  `idp-cli upgrade check --template-url` now name the extensions an update affects,
  from a change set or plan of the update; `idp-cli deploy --wait` refuses the update
  when one cannot be applied again afterwards (`--allow-stale-extensions` overrides
  that and prints what stays stale), and after the update applies each affected
  extension again with the template its stack runs now. An update made in the
  CloudFormation console, including from the web UI's **Update** link, does none of
  this. **Action:** update the main stack with `idp-cli deploy --wait`; after an
  update made in the console, run `idp-cli upgrade reapply-extensions --stack-name
  <StackName>`. Give the principal that runs it the permissions listed in
  [When a host update changes a host value](./feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value).
  Do not uninstall and reinstall an extension instead, which deletes the data its stack
  holds.
- ⚠️ **An extension reading parameters does not stop the main stack being deleted.**
  **Action:** uninstall the extensions before deleting the main stack.
- **A Terraform deployment of v0.7.0 publishes the same parameters**, and has no exports.
  `idp-feature-cli deploy` installs a v0.7.0 extension there with `HostValueSource=ssm`,
  and refuses an extension that reads exports only, and a Terraform deployment of an
  earlier release, which publishes no parameters.

## Terraform

- ⚠️ **From 0.6.15 or 0.6.16, upgrade through 0.6.18.** A Terraform deployment on either
  release cannot plan a direct upgrade to 0.7.0, because Terraform reports a dependency
  cycle ([#2860](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2860)).
  Upgrade it in this order:
  1. Upgrade to 0.6.18 with the 0.6.18 `idp-cli` and module.
  2. Run `terraform plan`, and run the same 0.6.18 deploy again until the plan is
     empty. From 0.6.15, one extra run is needed to restore an inline policy the
     first apply removes
     ([#2861](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2861)).
  3. Upgrade to 0.7.0 with the 0.7.0 `idp-cli` and module.

  From 0.7.1, `idp-cli deploy --terraform` upgrades a 0.6.15 or 0.6.16 deployment
  directly, and restores the inline policy itself.
  See [Upgrading to the release whose functions are container images](terraform.md#upgrading-to-the-release-whose-functions-are-container-images).
- **OpenTofu 1.10 or later is required; Terraform 1.7 or later is unchanged.** v0.7.0
  renames custom resources, and the module forgets each old one with a `removed` block
  carrying `lifecycle { destroy = false }`, so Terraform drops it from the state without
  running its previous release's Delete handler. OpenTofu before 1.10 cannot read that
  block and fails at `init`. The module's `required_version` still admits 1.7, because
  Terraform reads the same constraint, so `idp-cli deploy --terraform` and
  `idp-cli delete --terraform` check the binary and refuse OpenTofu before 1.10 before
  they run `init`. **Action:** if you deploy or delete the module with OpenTofu 1.7 to
  1.9, upgrade OpenTofu.
- **The module carries those `removed` blocks in every later release**, so a deployment
  that skips releases is still covered, and a block naming an address that is not in the
  state does nothing. The module's `idp-terraform.json` lists the forgotten addresses as
  `forgottenAddresses`, and the plan check of `idp-cli deploy --terraform` refuses a
  plan that deletes any of them, whatever the resource's type. If you apply the module
  from your own root configuration, review a plan for deletions of those addresses
  before you apply it.
- A Terraform deployment sends no CloudFormation Deletes, so the upgrade neutraliser is
  not part of the module.
- **The module needs the `hashicorp/random` provider, and keeps secret values out of
  plan and apply output.** It generates the MCP caller signing secret's value with a
  `random_password` resource, and reads the external OIDC identity provider's client
  secret with a data source, so neither value appears in a plan or apply log. No
  secret value changes on the upgrade: the MCP caller signing secret keeps its value
  and the MCP callers keep working. **Action:** if you install providers from a
  mirror, add `hashicorp/random` 3.9.1 or later to it; with an external OIDC identity
  provider, give the deploying credentials `secretsmanager:GetSecretValue` on the
  client secret (and `kms:Decrypt` on its customer managed key, if it has one). See
  [What an upgrade does to the module's secret values](./terraform.md#what-an-upgrade-does-to-the-modules-secret-values).
- **A failed upgrade plan leaves the state as it was.** The upgrade adopts the
  deployment's `awscc` resources by taking them out of state and importing them in the
  plan. When the plan fails, or the deploy's check refuses it, `idp-cli deploy
  --terraform` now puts the state back as it was before it started, so `idp-cli delete
  --terraform` still destroys those resources, and keeps the ones the module retains
  (the customer managed key among them) under their earlier `awscc` addresses; before,
  they stayed out of state until a deploy succeeded, and a delete in between left them
  standing. Three cases are not put back: a deploy killed between the adoption and its
  apply, a deploy whose apply started and failed (the state is then what the apply
  wrote), and a state that another apply, from someone sharing the backend, changed in
  between. **Action:** after a deploy that was killed, whose apply failed, or that logs
  that it could not put the state back, deploy again before you delete the deployment.
- **An upgrade from 0.6.15 imports the stack KMS key and its alias at `[0]`.** 0.6.15
  declared them through `awscc` with no `count`; v0.7.0 declares them with `count`,
  created only while `CustomerManagedKmsKeyArn` is empty, so each `import` block now
  names the instance key the new module declares rather than the one the state had.
  If you set `CustomerManagedKmsKeyArn` in the same upgrade, the new module has no key
  to import into, so Terraform refuses the plan with `Configuration for import target
  does not exist` and the state is put back as it was: the key is neither destroyed
  nor removed from state. `CustomerManagedKmsKeyArn` is a creation-time choice that no
  update can change, so the upgrade would be refused for it regardless. **Action:**
  upgrade with `CustomerManagedKmsKeyArn` as it was (empty). See
  [Upgrading from a module that used awscc](./terraform.md#upgrading-from-a-module-that-used-awscc).
- **An email subscription SNS deleted no longer stops the upgrade.** SNS deletes an
  email subscription to the alerts topic that is not confirmed within 48 hours, and
  Terraform then refuses to import it. The deploy leaves out the import of such a
  subscription, names it, and the plan creates it anew, so the alerts address gets a
  new confirmation message. Any other adopted resource that no longer exists is
  refused, naming it, because Terraform reports a wrong import id the same way and a
  stateful resource created anew would hide lost data. **Action:** if the deploy
  refuses one, find out what happened to it before you remove its earlier address
  from state. See
  [Upgrading from a module that used awscc](./terraform.md#upgrading-from-a-module-that-used-awscc).
- **New queues are created with SQS's 1 MiB maximum message size**, as a CloudFormation
  stack's are. Before, the `hashicorp/aws` provider gave a queue the template does not
  size its own default of 256 KiB. A queue keeps the size it was created with, so an
  upgrade changes no existing queue, as under CloudFormation.
- **Every function is replaced**, and some are destroyed before their replacement is
  created, so documents that arrive during the apply can fail. Upgrade while no
  documents are being processed.
- ⚠️ **With `EnableWorkflows=true`, the plan deletes the DMN engine's artifact bucket**
  (`aws_s3_bucket.engine_artifact_bucket`), which the earlier module listed as stateful,
  so `idp-cli deploy --terraform` refuses it and names it. Check that it is the only
  address named, and run the same deploy again with `--terraform-allow-replace-stateful`;
  if the apply stops with `BucketNotEmpty`, empty that bucket and apply again. Run
  again without the flag, the deploy is refused the same way until an apply succeeds.
  This was run on an upgrade from 0.6.17, with Terraform 1.17.1.

See [Upgrading to the release whose functions are container images](./terraform.md#upgrading-to-the-release-whose-functions-are-container-images),
[Upgrading](./terraform.md#upgrading) and
[What keeps an upgrade from replacing a resource](./terraform.md#what-keeps-an-upgrade-from-replacing-a-resource)
in Terraform deployment.

## See also

- [Deployment: Updating an Existing Stack](./deployment.md#updating-an-existing-stack)
- [Deployment: Container-Based Lambda Deployment](./deployment.md#container-based-lambda-deployment)
- [IDP CLI](./idp-cli.md)
- [Feature Platform developer guide](./feature-platform-developer-guide.md)
- [CHANGELOG](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/CHANGELOG.md)
