---
title: "Feature Platform — Developer Guide"
description: "How to build an extension and add it to the catalog"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Feature Platform — Developer Guide

How to build a new **extension** (feature) and add it to the catalog. For the
platform overview and runtime behavior, see
[Feature Platform](feature-platform.md).

## OSS vs Marketplace extensions

An extension is an independent CloudFormation stack that an admin installs into
the same account as the main IDP stack. There are two kinds, distinguished by
the catalog `source` field:

| | **OSS** (`source: oss`) | **Marketplace** (`source: marketplace`) |
|---|---|---|
| Audience | bundled with the open-source accelerator | closed-source, sold via AWS Marketplace |
| Where the template lives | the artifacts bucket, version-free base `<prefix>/extensions/<id>/` | a **per-Region seller bucket** you control, same version-free layout |
| Region-scoped? | no | **yes** — one published copy per supported Region (see below) |
| Catalog entry | `config_library/extensions-oss.yaml` (just a `path`) | `config_library/extensions-marketplace.yaml` (full metadata) |
| Install gate | none — installable directly | advisory entitlement check on the Launch button; the real gate is the Marketplace subscription plus your extension's own runtime check |
| UI CTA | **Install** | **Subscribe** → then **Install** |

Authoring the *feature itself* (manifest + UI bundle + CFN template) is
**identical** for both kinds. Only the **catalog registration** (the last step)
differs. Build and test as an OSS extension first; the Marketplace path layers
on entitlement + a per-Region seller bucket later.

### Marketplace catalog schema (1.2)

```yaml
schemaVersion: "1.2"
features:
  - featureId: idp-auto-optimizer
    displayName: "Auto Optimizer"
    description: "…"
    translations:                             # schema 1.2, optional
      fr-CA:
        description: "…"
    productCode: "q0k0s3zuuga46hle6fecx547"   # seller-side GetEntitlements
    productId: "prod-a5ee62vs2xa72"           # buyer-side Agreement API
    marketplaceListingUrl: "https://aws.amazon.com/marketplace/pp/prodview-…"
    latestVersion: ""                         # seed/fallback only — see below
    regions:
      us-west-2:
        sellerBucket: aws-ml-blog-us-west-2
        templateKey: artifacts/genai-idp-mp/extensions/idp-auto-optimizer/template.yaml
      us-east-1: { … }
      eu-central-1: { … }
```

Four rules the host relies on:

1. **`regions` is an explicit map, one entry per Region you publish to.** You
   need per-Region copies because the publish bakes Region-specific S3
   locations into the published template: the artifacts bucket and image list the
   stack's `ImageBootstrap` copies the extension's images from, and, for a function
   packaged as a zip, the absolute `s3://bucket/key` `CodeUri` that `sam package`
   writes, which must be in the function's Region. `idp-cli publish` writes the image locations for the bundled extensions it builds, and `idp-feature-cli publish` writes them for any other extension, after building its images (see [Extensions whose functions are container images](#extensions-whose-functions-are-container-images)). The host looks the
   caller's Region up and fails closed when it's missing — it **never derives a
   bucket name** from a basename plus the Region, because bucket names are global
   and guessable and a derived name could belong to somebody else.
2. **`templateKey` is version-free.** A version-bearing key goes stale on a stack
   Update. Versioned artifacts live under `<base>/<version>/` and your feature
   stack self-locates them from its baked `FEATURE_VERSION`.
3. **`latestVersion` is a seed/fallback.** The host reads `<base>/latest.json` at
   runtime for the "Update available" badge, so publishing a new extension
   version does **not** require re-releasing the accelerator. Your publisher
   already writes `latest.json` on every release.
4. **Artifacts must be public-read.** AWS Seller Ops fetches the registered Quick
   Launch template URL during listing review, and an arbitrary buyer account
   reads the rest at deploy time: CloudFormation fetches the template, the
   stack's `ImageBootstrap` copies the image blobs and manifests from the
   artifacts bucket, and Lambda fetches any code zips. There is no presign (it could only have covered the template, and its
   expiry broke long-running CFN Update sessions). Your commercial gate is the
   subscription plus a runtime entitlement check inside the extension.

Legacy schema 1.0 (flat `sellerBucket` + `sellerBucketRegion` + `templateKey`) is
still accepted as a deprecated single-Region fallback, and is honored **only for
its own declared Region**. Prefer `regions`.

Schema 1.2 adds the optional `translations` map to every catalog entry, open-source
and Marketplace alike; see
[Translating the catalog name and description](#translating-the-catalog-name-and-description).
It is additive, like 1.1: a host older than 1.2 ignores the map and shows the English.

## 1. Scaffold

```bash
# publish needs the SDK too, so install all three from the checkout
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_feature_sdk
idp-feature-cli init ./my-feature --feature-id my-feature --display-name "My Feature"
```

This copies [`feature-platform/feature-template/`](../feature-platform/feature-template/)
and substitutes the `featureId` / `displayName` / `version` placeholders. The
result is a working feature you can iterate on:

```
my-feature/
├── feature.yaml         # manifest (featureId, displayName, version, description, …)
├── template.yaml        # the feature's CloudFormation stack
├── feature-api/         # optional backend Lambda + HTTP API
├── feature-ui/          # React UMD bundle rendered inside the host UI
│   └── src/{entry.tsx, App.tsx}
└── ui-deployer/         # custom resource: copies the UI bundle into the host
                         # WebUIBucket and registers the feature on Create/Update
```

## 2. Implement the host contract

Three things make a feature work inside the host. The scaffold wires all three;
you fill in the behavior.

**UI bundle** — `feature-ui/src/entry.tsx` must register the component, and
`vite.config.ts` must externalise the host's shared libraries (React, ReactDOM,
Cloudscape, aws-amplify, react-router-dom) so the bundle shares the host's React
instance:

```ts
// __FEATURE_ID__, __FEATURE_VERSION__ and __FEATURE_DISPLAY_NAME__ are injected by
// vite.config.ts from feature.yaml at build time; do not hand-edit them.
window.IdpFeatures.register(__FEATURE_ID__, {
  Component: App,        // receives FeatureContext as props
  version: __FEATURE_VERSION__,
  displayName: __FEATURE_DISPLAY_NAME__,
});
```

The host-side half of this contract is
[`src/ui/src/components/feature-page/feature-host-globals.ts`](../src/ui/src/components/feature-page/feature-host-globals.ts).

That file also exposes a `window.IdpFeatureHost` helper namespace with two
members:

- `SafeMarkdown` — the host's XSS-sanitizing markdown renderer
  (rehype-raw + rehype-sanitize allow-list). Use it to render backend-emitted
  markdown/HTML (e.g. rule-validation summaries, which embed `<style>`,
  `<colgroup>`, and document-derived content) instead of bundling your own
  renderer. The Health Insurance Review sample wraps it in a small
  `HostMarkdown` helper that falls back to preformatted text on older hosts —
  see `feature-platform/sample-health-insurance-review/feature-ui/src/HostMarkdown.tsx`.
- `generateClient` — the host's own API client, for calling **host** API
  operations (`listDocuments`, `getDocument`, …). `generateClient().graphql({
  query, variables })` reads the operation name from the query string and sends
  `POST <host API>/op/<operation>` with the signed-in user's Cognito ID token,
  the same transport the host UI uses. The client has no list of operations of
  its own: what decides whether a call succeeds is the host API, which denies
  any operation it has no required-groups entry for (403, even for an Admin)
  and then applies that operation's group and per-object checks. An operation
  the host does not already declare therefore has to be added to the host —
  resolver, required groups, routing and the generated manifests, as listed in
  `.claude/skills/api-rbac-test/SKILL.md` ("Adding a new API operation") — and
  shipped in a host release; an extension cannot add one. Your extension's own
  operations belong on your own backend API (below). See [RBAC](./rbac.md) for
  where the host enforces authorization.

**Backend API (optional)** — if your feature needs a backend, `template.yaml`
creates an HTTP API + Lambda and outputs the endpoint. The ui-deployer writes it
to `InstalledFeatures.featureApiEndpoint`, and the host passes it to your UI as
`FeatureContext.featureApiEndpoint`. Authorize the API against the main stack's
Cognito User Pool (the host value `UserPoolId`, below); the UI gets a fresh token
via `context.getAuthToken()`. Give the API's stage an access log: every extension with a backend API
in this repository sets `AccessLogSettings` on its `AWS::Serverless::HttpApi`, sending
one line per request (never a body) to a log group of its own,
`/<stack name>/apigateway/FeatureApi`, encrypted with the host value
`CustomerManagedEncryptionKeyArn` and kept as long as the template's other log
groups. The Terraform module translated from the template carries the same setting.
Turning on an HTTP API stage's access log needs the CloudWatch Logs delivery
permissions API Gateway documents (`logs:CreateLogDelivery`,
`logs:PutResourcePolicy`, `logs:DescribeResourcePolicies` and the other delivery
actions) for whoever installs the extension.

**Host values** — the host publishes the values an extension needs, such as its
User Pool, its bucket names and its encryption key, as String parameters in AWS
Systems Manager Parameter Store, one per value:

```text
/idp/<MainStackName>/<Name>            for example /idp/IDP/UserPoolId
/idp/<MainStackName>/ContractVersion   1
```

`<Name>` is the suffix of the host's `<MainStackName>-<Name>` CloudFormation export
of the same value. A host keeps those exports for compatibility, but a host deployed
with Terraform has none, so the parameters are the source every host has. The
names, which form version 1 of the contract, are `HOST_VALUE_NAMES` in
[`lib/idp_feature_sdk/idp_feature_sdk/host_values.py`](../lib/idp_feature_sdk/idp_feature_sdk/host_values.py):

| Names | Present |
| --- | --- |
| `UserPoolId`, `UserPoolClientId`, `CustomerManagedEncryptionKeyArn`, `WebUIBucketName`, `TrackingTableName`, `TrackingTableArn`, `ConfigurationTableName`, `ConfigurationTableArn`, `ConfigurationBucketName`, `InputBucketName`, `OutputBucketName`, `WorkingBucketName`, `DiscoveryBucketName`, `TestSetBucketName`, `UsersTableName`, `UsersTableArn` | On every host with the Feature Platform |
| `EvaluationBaselineBucketName` | On every host with the Feature Platform, from 0.7.1 (contract revision 2) |
| `LoggingBucketName` (the host's access-log bucket) | On every host with the Feature Platform that has a logging bucket, from 0.7.1 (contract revision 4) |
| `ReportingBucketName`, `ReportingBucketArn` | When the host has a reporting bucket |
| `ReportingBucketKmsKeyArn` (the KMS key that encrypts the reporting bucket's objects: the host's own key for the bucket it creates, or the host's `ReportingBucketKmsKeyArn` parameter for an existing bucket) | When the host knows the reporting bucket's key, from 0.7.1 (contract revision 6): not on a host given an existing bucket without `ReportingBucketKmsKeyArn` |
| `TrackingIndexBackfillStateMachineArn` (the state machine that backfills the tracking table's `TypeDateIndex` after an upgrade; see [Listing Test Studio runs](#listing-test-studio-runs)) | On every host with the Feature Platform, from 0.7.1 (contract revision 6) |
| `ApplicationWebUrl` (the web UI's URL, ending in `/`), `HostVersion` (the host's release, such as `0.7.0`), `HttpApiFieldFunctionMapParameterName` (the name of the parameter holding the host API's resolver routing map; the map's keys are not part of the contract) | On every host with the Feature Platform; for extensions to read at run time |
| `WorkflowsApiUrl`, `WorkflowsIamApiUrl`, `WorkflowsIamApiId`, `WorkflowsTableName`, `CasesTableName`, `PoliciesTableName` | When the host is deployed with `EnableWorkflows=true` |

No value is a secret, so every parameter is a plain String in the standard tier.
The host's function ARNs are not in the set: find those functions at run time,
as the deployer does (below).

A template reads each value through this pair, and declares the parameter and
condition that select a branch. CloudFormation evaluates only the branch the
condition selects: the other branch's dynamic reference is not resolved, and its
import is not recorded.

```yaml
Parameters:
  HostValueSource:
    Type: String
    Default: exports
    AllowedValues: [exports, ssm]
Conditions:
  HostValuesFromSsm: !Equals [!Ref HostValueSource, ssm]
Resources:
  FeatureApiFunctionLogGroup:
    Type: AWS::Logs::LogGroup
    Properties:
      KmsKeyId: !If
        - HostValuesFromSsm
        - !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}'
        - { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }
```

The default is `exports` because a host of 0.6.18 or earlier publishes no
parameters, and its installer never passes `HostValueSource`; with that default an
extension of this release still installs and updates there. The installers of this
release pass `ssm` when the host publishes the set:

- `idp-feature-cli deploy` reads `/idp/<host>/ContractVersion` with
  `ssm:GetParameter`, which needs no CloudFormation access. When the parameter is
  there it passes `ssm`, whether the host is a CloudFormation or a Terraform
  deployment. When it is absent it passes `exports` to a CloudFormation host, and
  refuses a Terraform host, which has no exports to read instead. The read is made
  as the identity running the command, on every host, a host of 0.6.18 included,
  and also when `--role-arn` passes a CloudFormation service role. When that
  identity may not make it, the command stops before it creates anything and names
  the permission, the ARN and the identity. It does not fall back to `exports`,
  because a denied read cannot tell a host that publishes no values from one whose
  values it may not see, and on a Terraform host an extension reading exports
  would install unable to read its values. See
  [Permissions to install an extension](#permissions-to-install-an-extension).
- The host's own install and update links pass `ssm` when the extension's
  catalog entry lists `hostValueSources: [exports, ssm]`. `idp-cli publish` writes
  it into an open-source extension's entry from the template's `HostValueSource`
  parameter. A Marketplace extension's entry in `extensions-marketplace.yaml`
  states it, as it states `workflowServiceRoles`, because the publish never sees
  that template: add `hostValueSources: [exports, ssm]` once the published release
  declares `HostValueSource`, and not before, because CloudFormation refuses a
  parameter the template lacks. The publishers also write the field into each
  release's `manifest.json`.

CloudFormation resolves a `{{resolve:ssm:...}}` reference as the principal it
creates the stack as (the service role passed with `--role-arn`, or else the
deploying identity) when it creates the resource, and again on an update that
changes the text of the resource carrying it, and compares the resolved values.
Measured on throwaway stacks: switching a property between a literal and a reference
that resolves to the same value changes nothing, so moving an installed extension
from `exports` to `ssm` replaces none of its resources. A reference written as a
literal string is resolved again by an update that submits the same template; a
reference built with `!Sub`, which is how the pair writes every host value, is not:
resubmitting the template unchanged, with or without the SAM transform, leaves the
resource holding the old value. Pinning the reference to the parameter's version
(`{{resolve:ssm:/idp/${MainStackName}/<Name>:<version>}}`) changes its text, so an
update pinned to the new version resolves it, and one pinned to the version it
already holds changes nothing. That is how `idp-cli` applies an extension again (see
[When a host update changes a host value](#when-a-host-update-changes-a-host-value)).
An update that reuses the stack's stored template (`UsePreviousTemplate`, the
console's **Use current template**) resolves nothing again.
The extension's own roles need no SSM grant for values the template reads. A
function that reads a value at run time needs `ssm:GetParameter` on that value's
parameter only. A template may hold at most 60 dynamic references, so at most 60
pairs.

#### Permissions to install an extension

Two reads of the host's values happen during an install, by two different
principals, and both are on
`arn:<partition>:ssm:<region>:<account>:parameter/idp/<MainStackName>/*`:

| Who | Action | When |
| --- | --- | --- |
| The identity running `idp-feature-cli deploy` | `ssm:GetParameter` | Always, before anything is created, on every host and with or without `--role-arn`. Without it the command refuses, naming the permission, the ARN and the identity. With `--terraform` this identity also creates the extension, and Terraform reads each value with the same action |
| The principal CloudFormation creates the stack as: the CloudFormation service role passed with `--role-arn` (or chosen in the console), or else the identity itself | `ssm:GetParameters` | When the extension is installed or updated with `HostValueSource=ssm`, to resolve its `{{resolve:ssm:...}}` references |

So an identity that installs with a service role needs `ssm:GetParameter` itself,
and the service role needs `ssm:GetParameters`; an identity that installs without
one needs both. The second row rests on two statements in the AWS documentation:
when a stack has a service role, ["CloudFormation always uses that role for all
operations that are performed on that stack"](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/using-iam-servicerole.html),
and without one it uses a session from the caller's credentials; and resolving an
`ssm` dynamic reference [needs `GetParameters` on the parameter](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/dynamic-references-ssm.html#dynamic-references-ssm-permissions).
Neither page names the combination. It was measured: an identity holding
`ssm:GetParameter` and no `ssm:GetParameters` installed an extension with
`HostValueSource=ssm` and `--role-arn`, so the service role resolved its references. The example service role in
[`iam-roles/cloudformation-management/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/README.md)
holds `ssm:*`, and its `PassRolePolicy`, the policy for the identities that deploy
with it, grants `ssm:GetParameter` on the hosts it may deploy. The other
permissions an install needs are under
[Iterate one extension against a running host](#iterate-one-extension-against-a-running-host-deploy) below.

`idp-feature-cli deploy-pack`, the CloudFormation form, makes no read of its own:
it creates the pack's wrapper stack, and any extension stack inside it is
resolved by the principal CloudFormation creates the wrapper as. To update an
existing wrapper stack, the identity running it also needs
`cloudformation:GetTemplateSummary` on that stack, to read the defaults of the
wrapper it runs (see [Template parameters](#template-parameters---parameters)).
`deploy-pack --terraform` installs the extension through the same path as
`deploy --terraform`, so it makes the read as the running identity and refuses
when the read is denied. A host's **Install** and **Update** links open the
CloudFormation console as the signed-in identity, so that identity, or the
service role chosen on the console's permissions step, needs `ssm:GetParameters`
for an extension the link installs with `HostValueSource=ssm`.

The `RegisterFeature` custom resource lists the values the template reads in a
`HostValues` property, and the deployer sends them with the registration, with the
published artifact the stack came from (bucket, version-free prefix, version and
the stack's parameters, a NoEcho one by key only, and any value left out to keep
the record within 48 KB named in `omitted`). The host records both in the
extension's `InstalledFeatures` row. List a value your functions read at run time
there too, since no pair shows it. `idp_common.cfn.registration` builds both
fields. A host of 0.6.18 ignores them.

`idp-feature-cli validate` checks a template against all of this, with
`idp_feature_sdk.host_values.template_problems`: it refuses an `Fn::ImportValue` of a
`${MainStackName}-` export outside a pair, a dynamic reference to a host value
outside one, a pair whose two branches name different values, a name outside the
contract, a `HostValueSource` declared any other way, more than 60 dynamic
references, and a `HostValues` list that omits a value the template reads.

The names are append-only within contract version 1: a later host release does not
remove or rename one. CloudFormation refuses to delete an export another stack
imports, and it does not refuse deleting a parameter, so this rule is what stands in
for that. `scripts/tests/test_feature_stack_host_contract.py` compares the host's
set with a pinned earlier release's. That pin is still 0.6.18, which published
none, so the comparison has nothing to compare against and passes by construction
until the pin moves to 0.7.0, the first release that publishes the set.

#### Contract revisions and the client values

Within contract version 1 the contract grows by **revisions**. A revision adds
names and never removes or renames one, so it leaves `ContractVersion` at `1`: an
`idp-feature-cli` refuses a host whose `ContractVersion` is not the one it reads,
so raising it would stop every earlier `idp-feature-cli` from installing on the
host. A host publishes its revision as `/idp/<MainStackName>/ContractRevision`, and
a host that does not publish it is revision 1.

| Revision | Published by | Adds |
| --- | --- | --- |
| 1 | 0.7.0 | the host values above, `ContractVersion` and `HostDeploymentTool` |
| 2 | 0.7.1 | `ContractRevision`, the host value `EvaluationBaselineBucketName` (with its `<MainStackName>-EvaluationBaselineBucketName` export), and the client values `StateMachineArn`, `LookupFunctionName`, `DocumentQueueUrl` and `HITLTableName` |
| 3 | 0.7.1 | the client values the config, Test Studio, chat, attributes and tenancy commands read: `TestRunnerFunctionName`, `TestSetResolverFunctionName`, `TestResultsResolverFunctionArn`, `AbortTestRunsResolverFunctionArn`, `ReprocessDocumentResolverFunctionArn`, `ReviewQueuesResolverFunctionArn`, `HttpApiEndpoint`, `IdHelperChatMemoryTableName`, `ReportingDatabaseName`, `TenantIsolationMode`, `TenantGrantSource` and `AllowedSignUpEmailDomain`, published by the API resolver nested stack |
| 4 | 0.7.1 | the host value `LoggingBucketName` (with its `<MainStackName>-LoggingBucketName` export), where an extension's custom-resource bridge bucket logs its access on a Terraform install (see [The bridge bucket's access log](#the-bridge-buckets-access-log)) |
| 5 | 0.7.1 | `FeaturePlatformSimulatorControlEndpoint`, the marketplace simulator's IAM-authorized control endpoint, published only when the stack parameter of that name is set (`SIMULATOR_CONTROL_ENDPOINT_NAME` in `host_values.py`). Like `HostDeploymentTool` it has no export and no extension reads it; `idp-feature-cli` does |
| 6 | 0.7.1 | the host value `ReportingBucketKmsKeyArn` (with its `<MainStackName>-ReportingBucketKmsKeyArn` export), the key an extension that reads the reporting bucket's objects, or writes Athena query results there, grants itself `kms:Decrypt` and `kms:GenerateDataKey` on (see [Reading reporting data](#reading-reporting-data)), and the host value `TrackingIndexBackfillStateMachineArn` (with its `<MainStackName>-TrackingIndexBackfillStateMachineArn` export), which an extension that lists Test Studio runs needs (see [Listing Test Studio runs](#listing-test-studio-runs)) |
| 7 | 0.7.1 | the client value `DataRetentionInDays`, the host's retention period in days, which `idp-cli chat` and the SDK's chat keep the conversation memory they write for, published by the API resolver nested stack |

The client values (`CLIENT_VALUE_NAMES` in `host_values.py`) are what `idp-cli` and
the SDK need, together with some of the host values, to address a host by its name
without CloudFormation. They are published on every host with the Feature Platform,
by the CloudFormation template and the Terraform module alike, with one exception:
`AllowedSignUpEmailDomain` is published only when the stack parameter is not empty,
because a Parameter Store value cannot be, and a reader of revision 3 reads its
absence as an empty list.
They are not host values: they have no export, so an extension template cannot read
them through the pair, and `idp-feature-cli validate` refuses a template that names
one. See [How idp-cli finds a deployment](./idp-cli.md#how-idp-cli-finds-a-deployment)
for how they are read.

Compatibility rule: a reader that needs a name added in revision *N* checks that
`ContractRevision` is *N* or later, reads the names it needs, and treats an older
revision, another `ContractVersion`, or any missing name as "this host does not
publish what I need", falling back whole to the source it used before the revision
existed. A host of an earlier release therefore keeps working with a later client,
and a later host with an earlier client, which ignores names it does not know. An
extension that reads `EvaluationBaselineBucketName` needs a 0.7.1 or later host: an
earlier one has neither the parameter nor the export, so the extension's stack
fails to create there.

#### Reading reporting data

An extension that reads the reporting bucket's Parquet data, directly or through
Athena, reads the host values `ReportingBucketName` and `ReportingBucketArn` for
its S3 grant, and `ReportingBucketKmsKeyArn` for its key grant. Athena reads the
data and writes a query's results with the caller's credentials, so a function that
queries the bucket needs `kms:Decrypt` and `kms:GenerateDataKey` on that key.
Scope the grant to Amazon S3 (`kms:ViaService` `s3.<Region>.<URLSuffix>`), as the
host does for its own functions on an existing bucket's key. Without that grant a
query against a bucket encrypted with a key the function cannot use is refused. `ReportingBucketKmsKeyArn` is
published from contract revision 6, so an extension that reads it needs a host of
that revision or later (0.7.1); on an earlier host its stack fails to create. It is
also absent from a host given an existing reporting bucket without
`ReportingBucketKmsKeyArn`, because that host does not know the bucket's key (the
bucket may use SSE-S3 and need none). An installer that has to decide reads
`ContractRevision` first, as `published_reporting_bucket_kms_key` in
`host_values.py` does, and reads an absent value as "no key to grant". No
extension in this repository reads the reporting bucket.

#### Listing Test Studio runs

An extension that leaves Test Studio runs out of what it reads calls
`studio_run_submissions()` in `idp_common.agents.common.caller_context`. It refuses
unless the function's environment sets `TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN`
to the host's tracking-index backfill state machine, because until that state
machine's newest run after an upgrade has succeeded the tracking table's
`TypeDateIndex` can be incomplete. Set the variable from the host value
`TrackingIndexBackfillStateMachineArn`, and give the function's role
`states:ListExecutions` on that ARN and `dynamodb:Query` on
`<TrackingTableArn>/index/TypeDateIndex`, the index it reads the runs from, with
`TRACKING_TABLE_NAME` set from `TrackingTableName` (see
[Features that check the caller or use the analytics tools](#features-that-check-the-caller-or-use-the-analytics-tools)). The
value is published from contract revision 6, so an extension that reads it needs a
host of that revision or later (0.7.1); an installer that has to decide reads
`ContractRevision` first, as `published_tracking_index_backfill` in
`host_values.py` does.

#### The bridge bucket's access log

An extension's Terraform module holds a bucket its CloudFormation stack does not:
the custom-resource bridge's (`aws_s3_bucket.cfn_bridge`), which the translator adds
to run the template's custom resources. It logs its access where the template's own
buckets log, and in a template whose buckets log nowhere, which is every in-tree
extension but `pii-anonymizer`, to the host's logging bucket, under
`cfn-bridge-logs/<stack name>/`. The module takes that bucket as the variable
`cfn_bridge_access_log_bucket` (named in its manifest as
`bridgeAccessLogBucketVariable`, default null). `idp-feature-cli deploy --terraform`
reads `ContractRevision` and, from a host of revision 4 or later, the host value
`LoggingBucketName`, with the same `ssm:GetParameter` it reads the contract version
with, and passes it; the configuration a host's web UI shows passes the host's own
bucket. **A host of an earlier revision (0.7.0, or a
0.7.1 build before revision 4) publishes no logging bucket, so the extension still
installs there, and its bridge bucket keeps no access log;** the command says so. A
read that fails for any other reason stops the install, because an unreadable value
is not an absent one. A configuration run by hand sets the variable itself.

### When a host update changes a host value

An export another stack imports cannot change value, so CloudFormation refused a
host update that would have replaced, for example, the web UI bucket. A parameter
can change, and CloudFormation refuses nothing: an `ssm`-mode extension keeps the
value it resolved until an update changes the text carrying the reference, which
resubmitting its template unchanged does not do.
`idp-cli` closes that gap around every host update it makes, in three steps.

1. **Pre-flight.** `idp-cli deploy` on an existing host, `idp-cli deploy
   --terraform` and `idp-cli upgrade check --template-url` (or `--template-path`)
   predict which host values the update changes, and name every installed extension
   that reads one. For a CloudFormation host the prediction comes from a change set
   of the update, created with `IncludeNestedStacks` and the parameters the deploy
   will submit, read, and deleted again. For a Terraform host it comes from the saved
   plan the deploy is about to apply. The extensions and the values each reads come
   from the host's `InstalledFeatures` table (the `hostValues` the registration
   recorded) together with every `/idp/${MainStackName}/<Name>` the extension's
   running template names.
2. **Refusal.** The update is refused, before anything is changed, when an affected
   extension cannot be applied again afterwards: its stack is gone or mid-operation,
   its template cannot be read, it was installed with Terraform (see below), or a
   rehearsal of its re-apply fails. The rehearsal stages the extension's running
   template, creates a change set of the update the re-apply will make, and deletes
   it, which exercises `GetTemplate`, the staging bucket, `CreateChangeSet` with the
   stack's role, and CloudFormation resolving the extension's references with the
   caller's credentials. `idp-cli deploy` without `--wait` is refused the same way,
   because it does not stay to re-apply anything. `--allow-stale-extensions` updates
   anyway and prints each extension and value it leaves stale.
3. **Re-apply.** After the update, each extension in `ssm` mode that reads a value
   that differs between before and after the update is updated with the template its
   stack runs now (`GetTemplate` with `TemplateStage=Original`, never the
   version-free published template, which may already be a newer release), staged
   in the `idp-cli` configuration bucket because the extension templates are over
   CloudFormation's 51,200-byte inline limit, and every parameter at its previous
   value. Each host-value reference in that template is pinned to its parameter's
   current version, because CloudFormation does not resolve a `!Sub` reference again
   when the template is resubmitted unchanged; a reference whose value did not change
   is pinned to the version it already holds and its resource is left alone, so the
   update touches only the resources that read a changed value. The pins stay in the
   template the stack runs, and the next re-apply moves them; an update from the
   published template removes them again. Each update is waited for and reported. Which extensions to re-apply is
   decided from the values the host publishes before and after the update, not from
   the prediction, so a value the change set said may change but did not costs
   nothing, and one the prediction missed is still re-applied.

**What the pre-flight can predict.** A change set's entry for a host-value parameter
in a nested stack does not say whether its value changes. On a host update that
replaced the User Pool client, every host-value parameter of the Feature Platform's
nested stack carried a `Static` `ParameterReference` detail on its `Value`, and most
an action of `Dynamic`, whether its value changed or not; the `Value`'s
`DirectModification` detail was `Dynamic` in two change sets of that update and
`Static` in a third. The parent's entry for the nested stack named the cause (the new
client) but not which parameter it fed. So the pre-flight works each value out from
what it refers to, in the template the change set would deploy, and uses the change
set only for what happens to those things:

- `removed`: its parameter is removed, or is in the template the stack runs now and
  not in the one the update deploys.
- `will change`: a resource it refers to is removed, added or replaced; a stack
  parameter it refers to is given a new value (by the update, or by the parent stack
  from such a resource); or its `Value` is a literal that differs from the one in the
  template the stack runs now, in which case the new value is reported.
- `may change`: a resource it refers to may be replaced, or is modified in place
  while the value reads one of its attributes (`GetAtt`, `${Name.Attribute}`), which
  includes an output of a nested stack the update modifies; its `Value` expression
  differs from the one the stack runs now; the parent passes the nested-stack
  parameter it refers to a different expression; a condition that chooses between
  its `Fn::If` branches reads anything that changes; or a mapping it reads with
  `Fn::FindInMap` differs between the two templates.
- no change: a `Ref` of a resource modified in place, which keeps its physical id.

The new value is reported only where it is known: a literal such as `HostVersion`, or
a known value in a Terraform plan. Everywhere else it is "new value unknown until
deploy". A Terraform plan marks a value it cannot know as unknown, and that is
reported as `will change`. Conditions are not evaluated: both branches of an
`Fn::If` are read, and the condition itself is followed to what it reads. A value is
reported unchanged only when every stack the change set modifies, the nested change
set below it, and the template that stack runs now were all read and none of the
rules above applies; when a template cannot be read, the report says so and names the
extensions whose values are therefore not known until after the update. An intrinsic
the rules above do not cover (an `Fn::ImportValue` of another stack's export, say) is
read only as far as the references inside it, so a value built from one is reported
unchanged when nothing it refers to in the host changes. On the measured update
it reported `UserPoolClientId` as `will change` and two values read from a nested
stack's outputs (`ApplicationWebUrl`, `HttpApiFieldFunctionMapParameterName`) as
`may change`, and only `UserPoolClientId` changed.

**What it cannot predict.** It knows only the extensions the host's
`InstalledFeatures` table records, so a stack that reads `/idp/<host>/<Name>`
without registering is not found. It cannot see a value changed outside the update
(a parameter edited by hand, a resource replaced out of band). `Dynamic` evaluations
make it report `may change` for values that often do not change, which costs a
rehearsal before the update and nothing after it. An extension in `exports` mode
(or from before 0.7.0) imports `<host>-<Name>`; those are found with `ListImports`,
and a `will change` value one imports is refused whatever the override says, because
CloudFormation would refuse the update anyway. Switch such an extension to Parameter
Store first, which replaces nothing while the values are equal:
`idp-cli upgrade reapply-extensions --stack-name <host> --extension <feature id>
--host-value-source ssm`.

**Extensions still on `exports` are switched to Parameter Store.** When the host
publishes `/idp/<host>/ContractVersion`, the re-apply after `idp-cli deploy --wait`
and `idp-cli upgrade reapply-extensions` without
`--extension` also apply every CloudFormation-installed extension that runs with
`HostValueSource=exports` again with `ssm`, its template and other parameters
unchanged, so it stops importing the host's exports. With equal values that replaces
nothing. A switch that fails, for example because the service role the extension was
installed with lacks `ssm:GetParameters`, is reported as skipped rather than failed:
the extension keeps reading the exports, and the message names the command to switch it
once the cause is fixed. An extension whose template declares no `HostValueSource` (a
release before 0.7.0) is left alone. `reapply-extensions --keep-exports` (SDK:
`reapply_extensions(switch_to_ssm=False)`) leaves them all on `exports`, and
`--extension <feature id>` re-applies only what it names, switching it only with
`--host-value-source ssm`. The switch happens after the update, so it does not lift the
refusal above for an update that changes an export an extension imports; switch that
extension first.

**After an update `idp-cli` did not make** (the CloudFormation console, which the
web UI's **Update** link opens), nothing is predicted or re-applied. The link warns
an Admin which extensions read host values (or that they could not be read) and is
shown only after they acknowledge
that those may keep old values. Afterwards, `idp-cli upgrade check --stack-name
<host>` (with no template) reports each extension holding a value other than the one
the host publishes now, and `idp-cli upgrade reapply-extensions --stack-name <host>`
re-applies them. A reference the extension's template pins (every re-apply pins
them) is stale when the value its pinned version holds differs from the current
value (a newer version can hold the same value, after a rolled-back update or an edit
to the description), and unknown when the history no longer holds that version. For one
that is not pinned, the value the parameter held when the extension's stack was last
updated is read from its history and compared with the value now. Parameter Store
keeps a parameter's last 100 versions, so a value whose history no longer reaches
that moment is reported as unknown; and an extension update that resolved nothing
again (one that reused the stored template, or resubmitted it unchanged) moves that
moment without changing the value the stack holds, which this cannot see. For an
extension that has never been re-applied, name it explicitly: `idp-cli upgrade
reapply-extensions --stack-name <host> --extension <feature id>`.

**An extension installed with Terraform** (`idp-feature-cli deploy --terraform`,
recognised by its registration's `artifact.deployer`) reads its host values through
`aws_ssm_parameter` data sources, which Terraform reads again at every plan. Its
root configuration is on the machine that installed it, so `idp-cli` does not
re-apply it: the pre-flight refuses it and prints the command to run, `terraform
-chdir=./idp-feature-terraform/<host>-feature-<id> apply` (or in the `--terraform-dir`
it was installed with, `<dir>/extension` for one `deploy-pack --terraform` installed;
`tofu` for an OpenTofu install), which re-applies the module it runs now. Do not re-run
`idp-feature-cli deploy --terraform` for that, which installs the release its
template URL names. `idp-cli upgrade check` without a template does not check a
Terraform-installed extension. `idp_sdk._core.host_value_drift.register_reapplier
("terraform", ...)` is where a Terraform re-apply can be registered.

Do not uninstall and reinstall an extension to pick up a new value: that deletes the
data the extension's stack holds, such as the PII anonymizer's token vault.

The principal running `idp-cli` needs, beyond what the update itself needs:

- on the host's stack and its nested stacks: `cloudformation:CreateChangeSet`,
  `DescribeChangeSet`, `DeleteChangeSet`, `GetTemplate`, `ValidateTemplate` and
  `ListImports`;
- on each extension stack: `cloudformation:DescribeStacks`, `GetTemplate`,
  `ValidateTemplate`, `CreateChangeSet`, `DescribeChangeSet` and `DeleteChangeSet`
  (the rehearsal), `UpdateStack` and `DescribeStackEvents`, with everything an update
  of that extension needs (or the stack's service role holding it);
- `ssm:GetParametersByPath` and `GetParameterHistory` on `parameter/idp/<host>/*`,
  `ssm:GetParameter` on `parameter/<host>/feature-platform/installed-features-table`,
  and `ssm:GetParameters` on `parameter/idp/<host>/*` for CloudFormation to resolve
  the references;
- `dynamodb:Scan` on the `InstalledFeatures` table;
- for a template over the inline limit, which every extension template here is:
  `s3:PutObject`, `GetObject` and `DeleteObject` on the `idp-cli` configuration
  bucket (`idp-cli-config-<account>-<region>-<suffix>`), and `sts:GetCallerIdentity`
  and `s3:ListAllMyBuckets` to find it, or `s3:CreateBucket` and
  `s3:PutBucketPolicy` to create it when there is none. A staging failure is
  reported as the extension's problem, so it refuses the update rather than skipping
  the re-apply.

`idp-cli upgrade check` changes no stack, but its rehearsals stage each affected
extension's template in that bucket (creating the bucket if there is none) and
delete the staged copies again. A pre-flight that cannot take the before-update
values at all is printed as a warning and does not stop the update; nothing is then
re-applied, so run `idp-cli upgrade reapply-extensions` afterwards. One that stops
later keeps them, reports every value as one that may change, and the re-apply
after the update still runs.

The pins a re-apply leaves in an extension's template name parameter versions.
Parameter Store keeps a parameter's last 100 versions, and a parameter deleted and
created again starts at version 1, so a later update of that extension that reuses
its stored template (the console's **Use current template**) could name a version
that no longer exists; the next re-apply or an update from the published template
replaces the pins.

⚠️ **Nothing stops the host being deleted under an `ssm`-mode extension either.**
CloudFormation refuses to delete a stack whose exports another stack imports, so
a host with `exports`-mode extensions cannot be deleted while they are installed.
An `ssm`-mode extension holds no import, so the host's deletion succeeds and
leaves the extension stack pointing at resources that are gone. Uninstall the
extensions before deleting the host.

**Registration** — `template.yaml` must include the `RegisterFeature` custom
resource (provided by the scaffold's `ui-deployer/`) that invokes the host's
`registerFeature` Lambda directly on Create/Update. It unregisters the feature on a
Delete only when the stack is deleted (or the Terraform bridge destroys it) or a
later update removes the resource: a rename keeps the registration, and an update's
rollback keeps the version it returns to registered (the contract in
`lib/idp_common_pkg/idp_common/cfn/README.md`). Each unregister names its version,
so the host ignores a stale one. Without the resource the feature never appears in
the nav.

The deployer finds the host's three install-time functions when it runs, with
`idp_common.cfn.host_functions`, and the template imports none of their ARNs.
A host of this release names them `<MainStackName>-fp-register-feature`,
`<MainStackName>-fp-register-feature-hooks` and
`<MainStackName>-fp-apply-feature-config-preset`; on an older host, where those
names do not exist, the deployer reads the ARN from the host's export
(`<MainStackName>-RegisterFeatureFunctionArn` and its two siblings) with
`cloudformation:ListExports`. Do not import those three exports, or
`<MainStackName>-DmnEngineFunctionArn`: this release changes their values, and
CloudFormation cannot change an export while any stack imports it, so an importing
extension blocks the host's upgrade. The deployer's role needs
`lambda:InvokeFunction` on the fixed names of the host functions its code calls,
and no others, and on `function:<MainStackName>-*` only where the function's
`aws:cloudformation:logical-id` tag is one of those functions' (an older host's
generated names), with a `Deny` on functions tagged `idp:api-resolver=true`, which
take their caller from the event; and `cloudformation:ListExports`. The scaffold's
deployer calls only `register-feature`, and is granted only that; an extension
that also applies a configuration preset or registers hooks adds
`apply-feature-config-preset` or `register-feature-hooks` to both statements.
`scripts/tests/test_feature_stack_host_contract.py` holds each template's grant to
the functions its deployer's code names. The host exports these three
ARNs still, built from the fixed names so that their values cannot change again,
for extensions written before this release.

Each removal call (`unregisterFeature`, `unregisterFeatureHooks`,
`removeFeatureConfigPreset`) passes the extension's own version as `featureVersion`,
and the host ignores one that names a version older than the one registered. That
keeps an extension update from being undone by the previous version's uninstall.

**Images** — every function in the template is a container image built when the
extension is published, and the extension stack copies its own images into its own
repository. The scaffold carries the four resources that do it: `ImageRepository`,
`ImageBootstrapRole`, `ImageBootstrapFunction` (the one inline function, the main
stack's image bootstrap, whose code the publisher writes into the template) and
`ImageBootstrap`, which copies the images the template's own path selects from the
release's `images.json`. Every function, and anything else that pulls an image,
must have `DependsOn: ImageBootstrap`. The bootstrap's Lambda permission is scoped
to the stack's own function by the `aws:cloudformation:stack-id` tag rather than by
name, because CloudFormation shortens a long stack name in the names it generates.

**Upgrade neutraliser** — the scaffold also carries `UpgradeNeutraliser`, written by
`python3 scripts/feature_upgrade_neutraliser.py --write` between its BEGIN and END
lines, and run last in every update. When an extension stack is updated from a release
whose functions were zip files, CloudFormation renames `RegisterFeatureResource` to
`RegisterFeatureResourceG2` and sends the old one a Delete that runs the previous
release's uninstall. The neutraliser attaches a shim to that previous release's
`UiDeployerFunction` (and to any other function that served a custom resource) so the
Delete is answered without acting, and removes the shim again if the update rolls back.
It finds the stack's functions by their `aws:cloudformation:stack-id` tag and may change
only those whose logical id is one of its `Targets`. On a new stack it has nothing to do.
After adding a custom resource, run the script and commit the result;
`scripts/tests/test_feature_stack_host_contract.py` fails while the block is stale.

**The UI deployer needs the host's KMS key.** The host encrypts its web UI
bucket with its deployment key, so the role that copies your bundle into
`features/<featureId>/` must hold `kms:GenerateDataKey` (for each upload) and
`kms:Decrypt` (for a multipart copy) on that key, beside its `s3:PutObject`.
Without them the copy is refused and the feature's install or update fails.
The key's ARN is the host value `CustomerManagedEncryptionKeyArn`, which hosts from
earlier releases export too, so adding the grant does not tie a feature to a newer
host. The scaffold's `UiDeployerRole` carries it; a feature started from an earlier
scaffold adds the statement to the policy that grants the bucket write:

```yaml
              - Effect: Allow
                Action:
                  - kms:GenerateDataKey
                  - kms:Decrypt
                Resource: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]
```

Validate the manifest against the schema any time:

```bash
idp-feature-cli validate ./my-feature
idp-feature-cli show-schema          # full feature.yaml schema reference
```

### Entitlement enforcement is the extension's job

If you are shipping a **paid** extension, read this before you rely on anything
the host tells you about subscriptions.

The host passes your component a `uiAccessAllowed` boolean, and the reference
samples use it (`disabled={!uiAccessAllowed}`). That is a **UX affordance, not a
licence gate**, and it is important not to confuse the two.

> **Renamed in 0.6.5.** This field was called `subscriptionActive`, which
> invited precisely the wrong reading. If your extension destructures
> `subscriptionActive`, rename it — see the upgrade note in `CHANGELOG.md`.

Why it is not a gate:

- It is computed by the host and delivered to **code running in the end user's
  browser**, inside the **customer's own AWS account**.
- It reads `true` whenever `FeaturePlatformSubscriptionMode=auto` (checks off),
  whenever a marketplace simulator is configured, and whenever the live check was
  unreachable and the host allowed rather than locking out a possibly-paying
  customer (`advisory`). All three are under the account admin's control.
- Even with an honest host, a browser boolean is bypassable with devtools, and
  calling your feature's API directly skips it entirely.

Two extra fields let you tell the cases apart:

| Field | Meaning |
|---|---|
| `entitlementSource` | How the host reached its verdict — see the table below |
| `entitlementVerified` | `true` **only** when `entitlementSource` is `marketplace-live` and the state is ACTIVE. That is the only verified source |

The host also returns `licenseMode`, `declaredLicenseMode`, `catalogLicenseMode`
and `licenseModeMismatch` on `checkFeatureEntitlement`. Those are host-side
diagnostics rendered by the host's own feature page; they are **not** added to
`FeatureContext`, so the contract your extension consumes is unchanged.

`entitlementSource` reports **what happened when the host checked**, which is a
different axis from what kind of extension you are (that's the catalog's
`oss` / `marketplace`). One extension yields different sources depending on the
deployment:

| Source | Means | Verified |
|---|---|---|
| `marketplace-live` | Real buyer-side `SearchAgreements` answered — **against real AWS**. Reported only when no `AWS_ENDPOINT_URL_MARKETPLACE_*` override is in effect; the host derives this from the endpoint, not from `FeaturePlatformSubscriptionMode`, so no parameter combination can make a simulator answer claim this source | ✅ |
| `oss` | Not a paid extension — reported in *every* deployment mode | n/a |
| `simulated` | The answer did not come from real AWS Marketplace: either seller-side `GetEntitlements` (which returns an empty list from a buyer account, so it proves nothing), or **any** check made while a Marketplace endpoint override points boto3 at a simulator — including `SubscriptionMode=marketplace-live` | ✗ |
| `advisory` | The live check was **attempted and failed** (missing `aws-marketplace:SearchAgreements`, or the API is unavailable in the Region) and access was allowed rather than locking out a possibly-paying customer | ✗ |
| `auto` | Subscription checks are switched **off** stack-wide | ✗ |
| `none` | No `productCode` registered — state is `NONE`, access denied | ✗ |

`entitlementSource` is always one of these six values. A value the host's API
returns that is not in the table reaches your extension as `none`.

There is no separate source for "pre-release": a `Limited`-visibility Marketplace
listing is still a real listing and reports `marketplace-live`. `simulated` means a
simulator, i.e. development.

> **`marketplace-live` cannot be forged by configuration.** The reported source is
> derived from the endpoint the host's call actually used, not from any parameter.
> A simulator-backed check reports `simulated`, so `entitlementVerified` stays
> `false` and your warning still fires. If you match on the union literally, note
> that this **narrows** what `marketplace-live` means; it adds no new value, so no
> code change is required.

### Declare which authority YOU enforce against

Set `marketplace.licenseMode` in your `feature.yaml`:

```yaml
marketplace:
  productCode: <your product code>
  listingUrl: https://aws.amazon.com/marketplace/pp/prodview-XYZ
  licenseMode: marketplace-live   # none | simulated | marketplace-live
```

It is baked into your template at publish time and forwarded to the host through
`registerFeature` at install, where it lands on your `InstalledFeatures` row. The
host **prefers your value over its own catalog entry**, so its check lands on the
same authority you honour rather than on whatever the stack happens to be pointed
at — and it surfaces a mismatch when its catalog disagrees, instead of showing a
simulator-backed "Subscription active" you are going to ignore.

Omitting it means `none`: an extension that says nothing is not claiming to
enforce anything. That default is the opposite of the host catalog's
(`marketplace-live`) on purpose — you must never lock a paying customer out, and
the host must never over-claim verification.

**Or declare it wherever you already keep it.** The host does not care where the
value came from — only that `licenseMode` is in the `registerFeature` payload your
ui-deployer sends, alongside the `productCode` and `marketplaceListingUrl` it
already sends. If your template already holds the mode as a `Mappings` constant
that your functions read, use that and *omit* `marketplace.licenseMode`: two
declarations of one fact is the drift this field exists to detect, and the
mismatch detector would then be firing on a bug you introduced by having two
sources. The manifest route exists because it is where `productCode` and
`listingUrl` already live, not because it is privileged.

This does not change what you enforce or where. Your own runtime check against
your seller-side service remains the authoritative gate; `licenseMode` only tells
the host which authority to agree with.

Use `entitlementVerified` to decide whether to **warn**; never to decide whether
to **serve**.

> **The structural fact.** Software that executes in the customer's own AWS
> account cannot enforce its own licence. The customer owns the Lambda, its
> environment variables, and its code. No host-side design changes this.
> Enforcement requires the **seller** to hold something the customer needs at
> runtime.

What actually works, in descending order of strength:

1. **Seller-hosted activation — [the platform ships a ready-made service for
   this](../feature-platform/seller-entitlement-service/README.md).** Deploy it in
   your own seller account, register your `productId`, and your extension
   exchanges "I am AWS account X" for a short-lived, account-bound signed token.
   Entitlement is validated **in the seller account**, which is the only place
   `SearchAgreements` as `Proposer` answers. (`GetEntitlements` does not answer
   even there for a usage-based listing — verified — so it is only useful for SaaS
   *Contract* products.) The query shape is verified against a live seller account
   with positive and negative controls. Authentication uses API Gateway `AWS_IAM`, so the seller
   learns the caller's *verified* account without knowing buyer accounts in
   advance and buyers need no seller-issued credentials.

   This only bites if the token gates something of real value — a prompt/strategy
   config, a model-routing service, a hosted planner. If it gates nothing valuable
   it is deterrence, not enforcement; the README's threat model is explicit about
   that. Note a paid SaaS listing needs seller-side `BatchMeterUsage` for billing
   anyway, so this channel has to exist regardless — enforcement comes nearly free
   once metering does.
2. **Seller-hosted compute for the valuable part.** Strongest and heaviest.
3. **Detect, don't prevent.** Reconcile activations against subscriptions
   seller-side and handle it commercially.

The host does its part by making unverified access **visible** rather than
silent: the feature page shows a single "Access allowed without a verified
subscription · source: `<source>`" warning — and *only* that one, never alongside
a green "Subscription active" — and the `UnverifiedEntitlementGrant` CloudWatch
metric (namespace `GENAIDP`, dimensions `FeatureId` + `EntitlementSource`) fires
whenever a paid extension is served from `auto`, `advisory` or `simulated`. Note this is **customer-side observability** — it lands in
the customer's CloudWatch, not the seller's — so it helps an admin notice a
misconfigured or unsubscribed stack. It is not revenue protection.

### Optional: supply the help panel

While your page is shown, you can put your own content in the host's right-hand
tools (help) panel, in place of the host's Extensions panel, and ask the host to
open it:

- `setToolsContent(node)` puts `node` in the panel. Call it again whenever the
  content should change, for example when the user opens a different record.
  `setToolsContent(null)` gives the panel back to the host.
- `openTools()` opens the panel. The user can still close it.
- The host clears your content when your page unmounts or the user moves to
  another extension, so there is nothing to clean up. A call that arrives after
  that (a late promise, a timer) is ignored.

Call both from an effect or an event handler, never during render. The content
renders in the host's React tree with the host's Cloudscape, so a `HelpPanel`
is the natural shape for it:

```tsx
const App: React.FC<FeatureContext> = ({ setToolsContent, openTools, subPath }) => {
  useEffect(() => {
    setToolsContent?.(
      <HelpPanel header={<h2>Claims</h2>}>
        <p>How a claim moves from intake to decision.</p>
      </HelpPanel>,
    );
  }, [setToolsContent, subPath]);
  return <Button onClick={() => openTools?.()}>How this works</Button>;
};
```

If your extension never calls `setToolsContent`, the panel shows the host's
Extensions panel. When the subscription has expired, the host dims your page
and makes it non-interactive, but not the panel; keep anything in the panel
that acts on data behind `uiAccessAllowed`, as on the page.

### Optional: deep-linkable sub-paths

Every URL below `#/features/<featureId>/` reaches your extension, so a user can
bookmark a page inside it, for example
`#/features/insurance-claims/claims/<caseId>`, and `#/features/<featureId>` keeps
working. The host passes the part after your feature id as `subPath`, without a
leading or trailing slash and without the query string (`''` at your root,
`'claims/<caseId>'` above), and gives you `navigate(subPath, { replace? })` to
move within it:

```tsx
const App: React.FC<FeatureContext> = ({ subPath = '', navigate }) => {
  const [section, caseId] = subPath.split('/');
  if (section === 'claims' && caseId) return <ClaimDetail caseId={decodeURIComponent(caseId)} />;
  return <ClaimList onOpen={(id) => navigate?.(`claims/${encodeURIComponent(id)}`)} />;
};
```

A change of sub-path re-renders your component with the new value; it does not
remount it. `navigate('')` returns to your root, and `replace: true` replaces the
current history entry instead of adding one. `navigate` uses the value as given,
so encode each segment you build from data. If your extension is the stack's
landing page (`DefaultFeatureId`), a bookmarked sub-path opens directly: the
landing redirect applies only to URLs no route matches. As an alternative to
`subPath`, a nested `<Routes>` from `react-router-dom` in your bundle resolves
relative to your feature's URL, because the host routes `/features/<featureId>/*`
to it.

Declare these four fields optional (`subPath?: string`, and so on) and check for
them before calling, as the examples do: hosts older than them do not pass them.
The template's `feature-ui/src/types.ts` already declares them that way.

### Optional: side-navigation entries

Your registration can carry `nav`, a list of entries for the host's side
navigation:

```tsx
window.IdpFeatures.register('claims-desk', {
  Component: App,
  version: '1.2.0',
  displayName: 'Claims Desk',
  nav: [
    { label: 'Overview', subPath: '' },
    { label: 'Cases', subPath: 'cases', icon: 'folder' },
    { label: 'Reports', subPath: 'reports', icon: 'file' },
  ],
});
```

- The host shows a section titled with your extension's display name (the
  installed row's, as in the Extensions section), first in the navigation and
  expanded, with one link per entry in the order you give them.
- Each link opens `#/features/<featureId>/<subPath>`, which reaches your
  component with that `subPath` (see
  [Deep-linkable sub-paths](#optional-deep-linkable-sub-paths)). `''` is your
  root; leading and trailing slashes are ignored.
- The entry for the current sub-path is highlighted: an entry matches its own
  sub-path and everything below it, and the longest match wins, so `cases`
  stays highlighted on `cases/42` and `''` only where nothing else matches.
- `icon` is a Cloudscape icon name. The side navigation has no slot before a
  link's label, so the host shows the icon after it.
- `label` is shown as given; translate it from `locale` before registering if
  you want to, and keep it short.
- An entry without a non-empty string `label` and a string `subPath` is dropped.

The host learns your entries when your bundle registers, which is when your
page is first opened in the session; until then your extension appears only
in the Extensions section. The exception is the stack's landing extension
(`DefaultFeatureId`): the navigation loads its bundle itself as soon as the
installed list names it, so its section is there from sign-in on every page.
An extension without `nav` gets no section, and the navigation is what it was.
Hosts older than this field ignore it. The section is navigation only: it does
not change who may open your pages.

### The landing extension and landing groups

The stack parameter `DefaultFeatureId` makes one installed extension the page
users land on after sign-in. That extension is shown **full-bleed**, which
differs from every other extension's page in three ways:

- no "Document Processing > Extensions" breadcrumb, at its root or below it;
- no "up to date" banner: a one-line "Update available" notice appears only
  when a newer version is published, with an **Update** action for an Admin;
- the subscription notices ("Access allowed without a verified subscription ·
  source: `<source>`", "Subscription active") only for Admins.

The rest is as for any other extension, including the expired state (the page
is dimmed behind its "Subscription expired" banner for every user, which says
why) and the not-installed and not-subscribed pages. If the landing extension
needs to tell a business user something about its subscription, it can use
`entitlementVerified` and `entitlementSource` itself.

The stack parameter `LandingFeatureGroups` (comma-separated Cognito group names)
names the users for whom the landing extension is the whole application. A
user all of whose groups are listed, who is not an Admin, gets a reduced
navigation: the landing extension's section (from its `nav`) first and
expanded, then a collapsed **Document processing** group holding the navigation
they would otherwise see, which opens by itself when the page shown is one of
its entries. Everyone else, an Admin in a listed group included, gets the full
navigation, with any extension sections added first. A user also in a group
that is not listed gets the full navigation. Annotator-only and Reviewer-only
users keep their review-queue navigation, and the parameter has no effect while
`DefaultFeatureId` is empty.

⚠️ **This is navigation only.** Neither parameter changes what any user may
access: the routes and every API operation authorize exactly as they do without
them, so a landing-group user can still open any page their groups allow,
from the collapsed group or by URL. Use Cognito groups to restrict access. See
[An extension as the home page](feature-platform.md#an-extension-as-the-home-page)
for setting the parameters.

### Optional: follow the web UI's language

The host passes the web UI's language as `FeatureContext.locale`, a BCP 47 tag:
`en`, `fr-CA`, `ko`, or `en-XA` on test builds with the pseudo-locale. It is
always one of the languages the stack offers, resolved by the host from the user's choice and the browser, never read from
the URL. When the user switches language, the host re-renders your component
with the new value; it does not remount it, so your component keeps its state.

An extension that ignores `locale` keeps working and stays English. The
built-in labels of Cloudscape components inside it (a table's pagination
labels, a modal's close button) follow the host language anyway, because
extensions share the host's Cloudscape. Your extension's `displayName` and
`description` come from its catalog entry, and are translated there: see
[Translating the catalog name and description](#translating-the-catalog-name-and-description).

To translate your own text:

- Ship the translations inside `ui-bundle.js`: the template's ui-deployer
  copies only that file, and `idp-feature-cli build` rejects a bundle over
  1 MiB (1,048,576 bytes).
- Treat a tag you have no translation for as English; the host can add
  languages.
- Default to `en` when `locale` is absent: hosts older than this field do not
  pass it.
- For dates and numbers, pass the tag to `Intl`. The host formats `en` and
  `en-XA` with the browser's default locale; pass `undefined` for those two to
  match it.

```tsx
const messages: Record<string, { title: string; refresh: string }> = {
  en: { title: 'My Feature', refresh: 'Refresh' },
  'fr-CA': { title: 'Ma fonctionnalité', refresh: 'Actualiser' },
  ko: { title: '내 기능', refresh: '새로 고침' },
};

const App: React.FC<FeatureContext> = ({ locale = 'en' }) => {
  const text = messages[locale] ?? messages.en;
  return <Header variant="h1">{text.title}</Header>;
};
```

A library such as react-intl works too, if you bundle it; the host's message
catalogs are not available to extensions. Treat `locale` like any other prop:
never build HTML or a URL from it.

The extensions bundled with the solution declare their English as the web UI does,
with `defineMessages` in the file that shows it, and are translated with the web UI's
catalogs, which write each bundle its own translations (`make ui-i18n-extensions`, see the
[i18n README](../src/ui/src/i18n/README.md#the-bundled-extensions-text)), so their
code differs from the example above.

### Optional: pipeline hooks

A feature can run a Lambda at **extension points** in the document-processing
workflow. There are two kinds:

- **`preprocessing`** — a **single** hook that runs FIRST, before the
  BDA/pipeline routing decision (so it fires in both processing modes, even
  with OCR disabled), operating on the *source document*. While it runs the
  document's visible status is `PREPROCESSING`.
- **`postprocessing`** — a **single** hook that runs LAST, after evaluation and
  before the workflow's terminal state (also on the shared tail, so it too fires
  in both processing modes), operating on the *finished document*. Its mutation
  becomes the workflow output, so it reaches the tracking row, reporting, and UI.
- **Five post-step points** — `postOcr`, `postClassification`,
  `postExtraction`, `postRuleValidation`, `postSummarization` — a **list** of
  hooks invoked after the corresponding step, to enrich, validate, or react to
  results mid-pipeline. (`postAssessment` was removed in v0.6 when assessment
  folded into extraction.)

The host's `PipelineHooksDispatcherFunction` invokes registered hooks at each
point; the mechanism is inert until a feature registers one.

**1. Write the hook Lambda.** It's invoked synchronously with:

```json
{ "hookPoint": "postExtraction", "featureId": "my-feature",
  "document": { ... }, "section": { ... }, "executionArn": "arn:aws:states:...",
  "args": [ { "key": "...", "value": "..." } ], "argsMap": { "...": "..." } }
```

`document` is the document as the workflow carries it, which is normally a
compressed reference rather than the document itself: a small object with
`"compressed": true`, `document_id`, `status`, `num_pages`, the section ids and
an `s3_uri` naming the full document in the stack's working bucket. Resolve it
with `load_hook_document` (below) before reading pages, sections or results. It
arrives as the full document only on a stack running without a working bucket.

`args` is the hook entry's generic key/value settings (string values, opaque to
the platform); `argsMap` is the same list flattened to `{key: value}` for
convenience. Do your work and return any JSON result (surfaced to the workflow
under `$.HookResults`). A [routing table](./review-routing.md#reading-a-hooks-result)
that runs after your hook can test a key of a JSON object result, as
`hook_result` with the path `<featureId>.<key>`. A `preprocessing` hook may return `"halt": true` to
short-circuit the execution — the document ends in a terminal state instead of
being processed (e.g. `REDACTED_SUPERSEDED` when the hook spawned a redacted
copy). The Lambda **must** be tagged `idp:feature-id=<featureId>` (the host's
dispatcher only invokes tagged or `GENAIIDP-*`-named functions — the scaffold
tags feature Lambdas for you).

#### Writing a mutating hook

A hook can also **change the document** for the next step to consume, which is
how a feature injects business logic into the pipeline rather than just
reacting to it. Return the modified document under `updatedDocument`; use
`idp_common.hooks` so the round-trip is two calls:

```python
from idp_common.hooks import load_hook_document, updated_document_result

def lambda_handler(event, context):
    document = load_hook_document(event)      # resolves compressed refs for you

    # Business logic: anything on the Document model is fair game.
    for section in document.sections:
        if section.classification == "Unknown":
            section.classification = classify_with_my_rules(section)

    return updated_document_result(document, rulesApplied=True)
```

Requires `idp_common[core]` in the hook's `requirements.txt`, plus the
`WORKING_BUCKET` env var (import the host's `<MainStackName>-WorkingBucketName`
export) so compressed documents resolve.

Three things to know:

- **Load, don't build.** Constructing a `Document` from scratch drops
  `metering`, `metering_baseline`, `errors`, `hitl_metadata`, and
  `processing_issues`. Always load → mutate → return. `metering` is this run's
  usage and `metering_baseline` the earlier runs'; see
  [Pipeline hooks](feature-platform.md#pipeline-hooks). It also drops
  `config_overrides`, the settings a routing rule changed for the later steps of
  the run (see [Overriding settings in this run](review-routing.md#overriding-settings-in-this-run)).
- **Omitting `updatedDocument` changes nothing.** The document passes through
  byte-identical, so read-only hooks need no changes.
- **`postExtraction` is section-scoped** (it runs inside the section Map), so
  only section-level changes propagate there. Use `postClassification` or
  `postRuleValidation` for whole-document changes.
- **`postprocessing` has nothing downstream**, so its mutation matters only
  because it *is* the workflow output — that is what the tracker persists to
  DynamoDB, reporting, and the UI. It cannot set a terminal `status`, though: a
  successful execution is forced to `COMPLETED`.
- **Make mutations idempotent.** The workflow retries a hook dispatch on
  transient Lambda faults, so a mutation that *appends* can apply twice while
  one that *sets* is safe.
- **A page can carry a separate image for reviewers.** Set a page's
  `review_image_uri` to an image in the Output bucket, and the review screens show
  it, and export it, in place of `image_uri`, which every pipeline step and model
  goes on reading. The PII Anonymization extension uses this to send models a
  placeholder while reviewers see the page with tokens drawn in. Nothing in the
  pipeline reads `review_image_uri`, so it can never change what a model receives.

The dispatcher refuses an update that changes the document's identity (in an
inline document, or in the stored body a compressed reference points at), breaks
the `sections` list the Map iterates, or exceeds 5 MB inline — keeping the
pre-hook document and recording the reason under
`$.HookResults.<point>.Payload.results[].documentUpdateRejected` rather than
failing the workflow. Full contract and the per-point propagation table:
[Feature Platform → Pipeline hooks](feature-platform.md#pipeline-hooks).

**2. Declare it in `template.yaml` + the manifest.** Add the hook Lambda to your
feature's CloudFormation template, then map the hook point to that Lambda's
logical resource name in `feature.yaml`:

```yaml
# feature.yaml
pipelineHooks:
  postExtraction: MyExtractionHookFunction   # logical resource name in template.yaml
```

**3. Register at install (primary path).** The feature stack resolves those
logical names to ARNs and calls the host's `registerFeatureHooks` mutation on
Create (and clears them on Delete) — the same custom-resource pattern as
`registerFeature`. The host writes them into the active configuration
profile's `<step>.postHook` lists. Each entry is
`{ featureId, arn, order (default 100), onError (default continue), enabled, args }`;
`onError` is `continue` | `skip-remaining` | `fail`. `fail` aborts the document
at **every hook point the active processing mode reaches** (see "Gating with
`onError: fail`" below); before v0.6.9 it aborted only at `preprocessing`. Note
that `postOcr`, `postClassification` and `postExtraction` do not exist in BDA
mode, so a hook registered there never runs at all — and with `onError: fail` the
registration is **refused**, which fails your stack's install rather than handing
you a gate that cannot gate. Register a gating hook at `preprocessing`, which both
modes reach.

**`preprocessing` / `postprocessing` shape.** Unlike the post-step lists, these
two are standalone top-level config sections each holding ONE flat hook (its
fields live directly on the section, no list), editable in the View/Edit
Configuration UI:

```yaml
preprocessing:
  enabled: true               # default false
  featureId: pii-anonymizer   # owner label (for traceability)
  arn: <hook-lambda-arn>
  onError: fail               # continue | fail
  args:
    - { key: mode, value: redactcopy_and_stop }

postprocessing:
  enabled: true               # default false
  featureId: my-delivery
  arn: <hook-lambda-arn>
  onError: continue           # continue (recommended) | fail
  args:
    - { key: endpoint, value: "https://erp.example/ingest" }
```

**Gating with `onError: fail`.** Declare `fail` whenever the hook must gate
processing rather than merely observe it — PII redaction is the canonical case.
When a hook with that policy fails, the dispatcher raises a distinct
`HookFatalError` (defined in
`patterns/unified/src/pipeline_hooks_function/hook_errors.py`, a sibling module
because the dispatcher is deliberately packaged boto3-only and cannot import
`idp_common`). Every hook state in `patterns/unified/statemachine/workflow.asl.json`
catches that error name **before** its `States.ALL` catcher and routes to a
terminal Fail state — `PreprocessingHookFailed`, `PostStepHookFailed`, or, inside
the section Map, `PostExtractionHookFailed`. The execution ends FAILED and no later
step runs. A document of more than 30 sections runs its sections as child executions
of `ProcessSectionsDistributed`, where the same hook state is `PostChildExtractionHook`
and its Fail states `PostChildExtractionHookFailed` and
`PostChildExtractionHookUnconfirmedFailed`; the section's child execution fails there,
and the document's execution then fails as `ProcessSectionsFailed`.

Any other dispatcher fault (a timeout, a crash, or a configuration row the
dispatcher could not read) falls to `States.ALL`. At the post-step points that
catcher routes to a **policy check**: a second, cheap dispatcher call
(`policyCheck: true`) that invokes no hook and only reads whether any enabled hook
at that point declares `onError: fail`. If one does, nothing says the gate ran, so
the execution ends at `PostStepHookUnconfirmedFailed` (inside the section Map,
`PostExtractionHookUnconfirmedFailed`) with error `HookFailClosed`. If none does, the
document continues unmodified through the point's `Apply<Point>HookDocument` state,
so a fault in a hook that only observes does not discard an otherwise-good
document. The policy step retries transient Lambda errors and `HookConfigUnreadable`;
if it still cannot complete — the configuration unreadable, or the dispatcher failing
again — the execution fails at every post-step point, gated or not, because assuming
no gate was configured is the one answer that can be wrong in the dangerous
direction. The caught errors are on the `TaskFailed` events of the hook state and, if
it failed, its policy step, in the execution history. At every point but
`postSummarization` (where `$` is the document itself and must stay unmodified) they are
also in that point's `HookResults` entry: as `dispatchError` when the policy step
answered, or as `error` (the hook's) and `policyError` (the policy step's) when it did
not.

A configuration row that cannot be read, or that is absent for the version a document
names, is never treated as "no hooks registered":
the dispatcher raises `HookConfigUnreadable` instead. Every hook state retries it with
backoff, five times (about a minute) at every hook state. After that, at a post-step point it reaches the policy check above,
which retries it again before failing the document; at `preprocessing` it fails the
document at `PreprocessingHookFailed`, on every
deployment whether or not a hook is registered, because a configuration that cannot be
read there cannot be known to carry no gate. One absence is an answer rather than an
unknown: with no active profile, the dispatcher falls back to `Config#default`, and if
that row does not exist there are no hooks to run.

This makes the hooks dispatcher a dependency of every document, including on a stack
with no hooks registered: if the dispatcher function cannot run at all (throttled
account concurrency, a broken deployment of it), both the hook state and its policy
check fail, and documents fail at their first hook point, `postprocessing` included,
where the outputs are already written. To be told when this happens, alarm on failed
executions whose error is `HookFailClosed` or that end in `PreprocessingHookFailed`.

Two consequences for hook authors. First, the caught name is the exception
class's `__name__` as the Lambda runtime reports it in the function-error
payload's `errorType`; renaming `HookFatalError` without also renaming it in the
ASL would silently restore the bug, which is why
`patterns/unified/tests/test_workflow_hook_fatal_catch.py` reads the name from
the module and asserts the ordering for every hook state it discovers in the
file. Second, catcher order is the whole mechanism: `States.ALL` matches
`HookFatalError` too, and ASL takes the first matching catcher, so a fatal-error
entry placed after `States.ALL` is dead configuration.

⚠️ **Before v0.6.9, `fail` was only honoured at `preprocessing`.** At the six
post-step points the `States.ALL` catcher matched the dispatcher's failure first
and routed the document forward, so a gating hook could fail and the document was
processed as though it had succeeded, with no signal
([#919](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/919)).

⚠️ **Three of the seven hook points do not exist in Blueprint mode, so a `fail` policy
there has nothing to gate.** Walking the ASL graph from `PreprocessingHook` down each
side of the `CheckProcessingMode` Choice: `PreprocessingHook` precedes the Choice, so
it runs in both modes; the BDA branch (`CheckExistingBdaData`) reaches only
`PostRuleValidationHook`, `PostSummarizationHook` and `PostprocessingHook`; the
Pipeline branch (`OCRStep`) additionally reaches `PostOcrHook`,
`PostClassificationHook` and — inside the `ProcessSections` Map —
`PostExtractionHook`, which for a document of more than 30 sections is
`PostChildExtractionHook` inside `ProcessSectionsDistributed`. In Blueprint mode
there is no state to invoke the dispatcher for those three points, so nothing raises
`HookFatalError` and no catcher fires.

Because nothing runs at those points, nothing there can report the problem
either, so the host does it from the places that do run. Both hook-install paths
**refuse** an `onError: fail` registration at a point the target configuration's
mode cannot reach — `registerFeatureHooks`, and `applyFeatureConfigPreset` for a
hook shipped inside a config preset (the path the bundled extensions use) — while
an advisory policy is accepted with a warning, and a hook registered
`enabled: false` is left alone because it gates nothing anywhere. The
`preprocessing` dispatch — ahead of the routing Choice, in both modes — then lists
every unreachable registered hook at
`$.HookResults.preprocessing.Payload.unreachableHooks`, reading the mode from the
document rather than the config, which is what covers a `use_aws_blueprints` flip made after
the hook was registered.

The reachability table all three consumers read is GENERATED from the state
machine definition by `scripts/generate_hook_point_reachability.py` into
`hook_point_reachability.py` beside the dispatcher, beside
`register_feature_hooks`, and in `idp_common/config/` — a hand-written list of
three point names would go stale the moment a point moved.
`patterns/unified/tests/test_hook_point_reachability.py` re-derives it from the
ASL and fails if any committed copy drifts or if the per-branch table changes.
Mapping the three points onto BDA's own output boundaries remains open under
[#982](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/982);
the mode-by-point table is in
[Feature Platform → hook points by processing mode](feature-platform.md#not-every-hook-point-exists-in-every-processing-mode).

**Diagnosing an aborted document.** The tracking row and UI show only `FAILED`.
The failing hook's `featureId` and the underlying error are on the
`ExecutionFailed` event in the Step Functions execution history. At the six
post-step points, `PostStepHookFailed` and `PostExtractionHookFailed` build their
`cause` with `CausePath`/`States.Format` from the dispatcher's own message, which
is `Pipeline hook <featureId> at <point> failed and onError=fail: <error>`, so
the `ExecutionFailed` event names the hook directly. For `postExtraction` in a
document of more than 30 sections that event is on the section's child execution:
the document's own `ExecutionFailed` event reports `ProcessSectionsFailed`, and the
child is reached through the Map Run on the `ProcessSectionsDistributed` entry of its
history. The web UI's flow view and the Error Analyzer read that child for you. `PreprocessingHookFailed`
keeps a static `cause`: it is reached by a `States.ALL` catcher, whose error
output is not guaranteed to carry a `Cause` to interpolate, and `preprocessing`
holds exactly one hook so the identity is never ambiguous. For that point, read
the `TaskFailed` event for `PreprocessingHook` — a Fail state's `cause`
*replaces* the original error on the `ExecutionFailed` event.

For `postprocessing`, keep the `continue` default unless the hook truly gates
delivery — `fail` marks a document FAILED after every processing step already
succeeded. Two more things to know about this point:

- It runs **inside** the execution, so a slow hook extends per-document latency
  and holds a concurrency slot. For fire-and-forget delivery use the
  [EventBridge post-processing hook](post-processing-lambda-hook.md) instead.
- A document held in a **review queue** does not reach it while it waits: the
  hook fires on the run after the review. A document reviewed outside a review
  queue (the Default review queue is disabled) is not held, so the hook fires
  **while that review is pending** and again after it completes; for those,
  branch on the document's `hitl_status` / `hitl_triggered` /
  `hitl_sections_pending` fields — remembering they are omitted when falsy, so
  absent means "no HITL". Make the hook idempotent either way. See
  [When hooks fire](feature-platform.md#when-hooks-fire).

**A hook does not fire on every run.** A run starts at the step its run plan names
(a reprocess from a later step, the run after a completed review) and fires the
hooks of the steps it does. The payload's `runKind`, `startStep` and `reviewed`
fields say which run the hook is in. In particular:

- `postRuleValidation` fires before a document is held for review and again after
  the review is completed. A hook that should act on the values a reviewer
  confirmed checks `reviewed`, not `runKind`: the run after a completed review
  carries `runKind` `review_completed` in both cases below, and `reviewed` tells
  them apart. The
  [Health Insurance Review sample](../feature-platform/sample-health-insurance-review/)
  (0.2.3) stores both fields with each result for that reason.
  - The run applies the reviewer's corrections to the existing values
    (`startStep` `apply_review_changes`): `reviewed` is `true`.
  - The run extracts sections again first, because the reviewer added a section or
    changed a section's pages, or a section has no extracted values (`startStep`
    `extraction`, Pipeline mode): `reviewed` is `false`. The newly extracted values
    are not confirmed by a reviewer, although the corrections saved for those
    sections are set on them before policy rule validation runs. The routing rules
    can then hold the document again.
- `preprocessing`, `postOcr` and `postClassification` do not fire on the run after
  a completed review. `postExtraction` fires on it only for a section it extracts
  again.
- A document that is sent back is processed again from classification (from the
  beginning in Blueprint mode), with `runKind` `sent_back` and `reviewed` `false`, and
  fires the hooks of every step that run does.

⚠️ **Two hooks run in both runs, and must be idempotent.** `postRuleValidation`
runs before a document is held and again after its review, and `postExtraction`
runs again for each section the run after a regroup extracts again. A hook at
either point that writes somewhere must produce the same outcome when it runs a
second time for the same document: key what it writes by document and section,
and overwrite rather than append.

**Review results in the event.** When a queue with a questionnaire has been
answered in the document's current processing, every hook in the run after that
review, and the [post-processing Lambda](post-processing-lambda-hook.md), receive
the results themselves, oldest first: `reviewResults`, a list of results, or
`reviewResultsUri`, an S3 URI in the working bucket holding that list when it is
larger than 64 KB. Each result carries the `queue`, the `cycle_id`, the
questionnaire `id` and `version` it answers, the `outcome` (`complete` or
`rejected`), who submitted it and how (`submitted_by`), the `answers` by the keys
the Admin chose, and the `labels` of choice answers. The run itself carries only
references; the dispatcher reads each result from the review queue table every
time it builds an event, so a retried hook gets the same results; if it cannot
read them, the hook counts as failed and its `onError` applies. To read
`reviewResultsUri`, the hook's role needs `s3:GetObject` on
`<WorkingBucket>/review_results/*` and `kms:Decrypt` on the stack's key. A
document with no result gets the event it always got. A hook cannot change which results a run
carries. **Answers are user input:** treat them as data, render them as plain
text, and never put them in a model prompt. See
[Queue questionnaires](review-queues.md#questionnaires).

Because each of these points holds a *single* hook, only one feature can own it:
registering over another feature's hook is refused rather than silently
disabling it.

**Escape hatch (no feature install).** For custom business logic outside the
feature-install flow, an admin can add `postHook` entries — or fill in the
`preprocessing` / `postprocessing` sections — in a configuration profile directly (same
shapes as above).
The hook Lambda still needs the `idp:feature-id` tag or a `GENAIIDP-*` name to
clear the dispatcher's IAM check. This is handy for one-off integrations, but
installable features should use `registerFeatureHooks` so hooks are
added/removed with the stack.

**Verifying a hook actually fired.** Asserting on your feature's own output
cannot distinguish "the hook ran and decided nothing" from "the hook was never
invoked" — from the feature's data store the two look identical. The dispatcher
reports both the count and the configuration profile it resolved, so check those
instead:

```python
# From the workflow execution history, at the hook state's exit:
payload = output["HookResults"]["postRuleValidation"]["Payload"]
assert payload.get("invoked", 0) > 0, "the dispatcher never invoked the hook"
assert payload["configVersion"] == expected_profile
```

`invoked: 0` with a `configVersion` you did not expect means the hooks are
registered in a different configuration profile than the one the document
resolved — activate the right profile, or choose it per document via
`config_version`.

See [Feature Platform → Pipeline hooks](feature-platform.md#pipeline-hooks) for
the full contract.

### Optional: ship a configuration preset

A vertical feature often needs a specific accelerator configuration (custom
document classes, extraction prompts, rule-validation policy classes, …). A
feature can **bundle that configuration** and apply it at install:

**1. Add the preset file and declare it in the manifest.**

```yaml
# feature.yaml
configPreset:
  path: config-preset/my-config.yaml   # repo-relative; uploaded verbatim by the publisher
```

**2. Apply at install.** The feature stack's ui-deployer downloads the preset
and calls the host's `applyFeatureConfigPreset` operation, which writes it as a
**non-active [Configuration Profile](configuration-profiles.md) named after the
feature**: `<featureId>`, with no version suffix.

**One profile per feature, one revision per release.** This used to be
`<featureId>-v<version>` — a new *profile* for every release, and a profile is an
access-control object (an admin has to add it to every scoped user's
`allowedConfigVersions`), a document-visibility partition, and a permanent row in
the Configuration Profiles table. Twelve releases meant twelve of those. Your
feature's releases are now revisions of one profile, visible in its **Revision
history**, and an upgrade that does not change the preset records nothing.

The preset is merged over the host's `Config#default` at install time and stored
as a full configuration, so the recorded revision is the same shape a later admin
edit produces — otherwise the first diff after an admin's edit would show the
entire configuration as new.

Installation **never changes the active configuration** — an admin reviews the
preset on the **Configuration** page and activates it deliberately. On uninstall
the feature calls `removeFeatureConfigPreset`, which deletes `<featureId>` and any
legacy `<featureId>-v*` profiles together with their revision history. If the
feature's profile is active, `default` is activated first — a feature's config
carries its hooks inline, so leaving it active after uninstall would leave every
document pointing at deleted Lambdas. The one case where the profile survives is
an active profile with no `default` to fall back to: no active configuration fails
*all* processing, which is worse than dangling hooks.

This pairs naturally with pipeline hooks: ship the configuration the vertical
needs *and* the hook that reacts to its results.

### Host values for features that read processing results

Features that read pipeline output read these host values (in addition to
`TrackingTableName` and `CustomerManagedEncryptionKeyArn`), each through the pair
described under [Host values](#2-implement-the-host-contract):

| Host value            | For                                                            |
| --------------------- | -------------------------------------------------------------- |
| `OutputBucketName`    | Reading processed-document results (e.g. consolidated summaries) |
| `WorkingBucketName`   | Loading the compressed document payload a pipeline hook receives |
| `DiscoveryBucketName` | Driving the host's Rules Discovery flow from a feature UI     |

### Features that check the caller or use the analytics tools

A backend behind your own HTTP API receives the caller's verified claims from the
JWT authorizer at `event["requestContext"]["authorizer"]["jwt"]["claims"]`. That
authorizer delivers `cognito:groups` as one bracketed, space-separated string,
`"[Admin Reviewer]"` (`"[]"` for no groups), rather than as a list. Read the groups
with `idp_common.document_scope.caller_groups(claims)`, which accepts that form, a
list and the REST API's comma-joined form, and matches names exactly. A string that
opens or closes a bracket without being well formed yields no groups.
A backend whose image does not install `idp_common` reads the claim with a
byte-identical copy of `lib/idp_common_pkg/idp_common/cognito_groups.py` committed
beside its handler (`from cognito_groups import groups_from_claim`), as the sample
extensions do, rather than parsing it by hand.

The agent tools in `idp_common.agents` that read documents, log lines or reporting
rows on a user's behalf apply that user's limits themselves, and refuse every call
when no caller is recorded. Those are the analytics agent's `run_athena_query` and
every Error Analyzer tool except `analyze_system_performance`, which returns only
aggregate figures and applies no caller check. Record the caller around the agent
run with `caller_scope(claims)` from `idp_common.agents.common.caller_context`,
passing the verified claims:

```python
from idp_common.agents.common.caller_context import caller_scope


def handler(event, context):
    claims = event["requestContext"]["authorizer"]["jwt"]["claims"]
    with caller_scope(claims):
        return run_my_agent(event)
```

Work with no request behind it, such as a scheduled job or a queue consumer, has no
claims of its own. It must resolve the claims of the user who owns the work (stored
with the job when that user created it, for example their `email`, `sub` and
`cognito:groups`) and record them the same way. Passing empty claims does not make
the tools unrestricted: with no `email` or `sub` claim the caller's scope cannot be
looked up, so every call is refused.

The function that runs the tools needs, in addition to the Athena, log and trace
access of the tools you use:

- **The host's encryption key**: `kms:Decrypt` on the host value
  `CustomerManagedEncryptionKeyArn`, because the tables below are encrypted with
  it. Without it every read below fails, and every non-Admin call is refused.
- **Users table read** (host values `UsersTableName` and `UsersTableArn`):
  `dynamodb:GetItem` on the table and `dynamodb:Query` on its `EmailIndex`, with
  `USERS_TABLE_NAME` set. This is the lookup of a non-Admin caller's
  configuration-profile scope; without it every non-Admin call is refused.
- **Configuration table read** (`ConfigurationTableName`, `ConfigurationTableArn`):
  `dynamodb:GetItem` and `dynamodb:Scan` on the table, with
  `CONFIGURATION_TABLE_NAME` set. The scan is `list_config_versions`, which
  resolving the active configuration profile falls back to when the stack's
  active-profile pointer is absent (a stack deployed before the pointer existed)
  or cannot be read.
- **For callers without Test Studio** (any role other than Admin, Author and
  Annotator), `run_athena_query` also leaves out the rows of Test Studio runs,
  which needs `dynamodb:Query` on the tracking table's `TypeDateIndex`
  (`TRACKING_TABLE_NAME`) and `states:ListExecutions` on the host's tracking-index
  backfill state machine (`TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN`, from the host
  value `TrackingIndexBackfillStateMachineArn`; see
  [Listing Test Studio runs](#listing-test-studio-runs)). Without them those
  callers' queries are refused.

See [Agent tools answer as the caller](../lib/idp_common_pkg/idp_common/agents/README.md#agent-tools-answer-as-the-caller)
for what each check applies.

### Host values and registration for features that call the Workflow API

A feature whose backend calls the [Workflow API](workflows-api.md) reads these host
values. The host's workflows stack publishes them, as both parameters and exports, only
when the host is deployed with `EnableWorkflows=true`, so a feature that reads them
cannot be installed on a host without workflows:

| Host value           | For                                                                   |
| -------------------- | --------------------------------------------------------------------- |
| `WorkflowsApiUrl`    | Base URL of the host REST API: `POST {url}/op/{operation}` with a signed-in user's Cognito token |
| `WorkflowsIamApiUrl` | Base URL of the IAM route: `POST {url}/op/{operation}`, signed with SigV4 |
| `WorkflowsIamApiId`  | The `execute-api:Invoke` grant on `.../{id}/*/POST/op/*` in the feature's role |
| `WorkflowsTableName` | Read-only access to workflow definitions and rule sets                |
| `CasesTableName`     | Read-only access to the case store                                    |
| `PoliciesTableName`  | Read-only access to policy records and running totals                 |

The host also exports `<MainStackName>-DmnEngineFunctionArn`, the DMN engine's `live`
alias, which is not a host value: this release changes its value, and an extension that
imports it blocks the host's upgrade. Find the function at run time instead.

An IAM grant is not enough to call the IAM route: the calling role also needs a
registered **service role**. Declare the service roles the feature needs in
`feature.yaml`:

```yaml
workflowServiceRoles: [designer, policy-librarian]
```

`idp-cli publish` copies the list into the feature's catalog entry (for a Marketplace
feature, put the same `workflowServiceRoles` list on its entry in
`extensions-marketplace.yaml`). At install, the feature's `registerFeature` call passes
`workflowServicePrincipals`, a map from each calling role's ARN to the service roles it
needs. The host checks that every role is an `AWS::IAM::Role` of the feature's own stack
(not a nested stack of it), or, for a Terraform install on a Terraform host, that its
has the name the extension's own Terraform module generates for it (see [Terraform hosts](#terraform-hosts---terraform)),
and that every service role is in the catalog entry's list.
A registration within the list takes effect at once; for a feature installed from source,
whose catalog entry carries no list, it waits for an Admin to approve it. The checks, the
statuses and the Admin operations are described in
[Workflow API: who the caller is](workflows-api.md#who-the-caller-is).

## 3. Add to the catalog

This is the step that makes the feature discoverable. Choose based on kind.

**OSS** — add the project directory to
[`config_library/extensions-oss.yaml`](../config_library/extensions-oss.yaml):

```yaml
features:
  - path: feature-platform/sample-feature
  - path: feature-platform/my-feature        # ← your feature (committed to the repo)
```

`idp-cli publish` then builds it and emits a `source: oss` catalog entry
automatically. UI metadata comes from your `feature.yaml`.

**Marketplace** — publish the feature artifacts to your seller bucket **in every
Region you support** (see step 4), create the AWS Marketplace listing, then add an
entry to
[`config_library/extensions-marketplace.yaml`](../config_library/extensions-marketplace.yaml):

```yaml
features:
  - featureId: my-feature
    displayName: "My Feature"
    description: "One-line description shown in the nav and on the feature page."
    productCode: "<marketplace-product-code>"   # seller-side GetEntitlements
    productId: "prod-<id>"                      # buyer-side Agreement API
    marketplaceListingUrl: "https://aws.amazon.com/marketplace/pp/<id>"
    latestVersion: "0.1.0"                      # seed/fallback; latest.json is authoritative
    regions:
      us-east-1:
        sellerBucket: "<your-seller-bucket-us-east-1>"
        templateKey: "extensions/my-feature/template.yaml"   # version-free
      us-west-2:
        sellerBucket: "<your-seller-bucket-us-west-2>"
        templateKey: "extensions/my-feature/template.yaml"
```

See [Marketplace catalog schema (1.2)](#marketplace-catalog-schema-12) for the
four rules the host relies on. In short:

`templateKey` is **version-free**: each publish overwrites
`extensions/<id>/template.yaml`, and its directory `extensions/<id>` is the
version-free base the host passes to the feature stack as `FeatureArtifactPrefix`.
Versioned artifacts (UI bundle, config preset, agent source) live under
`extensions/<id>/<version>/`; the stack derives the `<version>` subfolder from its
baked `FEATURE_VERSION`, so no version-bearing value is stored as a stale-able CFN
parameter.

One entry per Region is required rather than one entry with a bucket basename,
because the publish bakes Region-specific S3 locations into the published
template (the artifacts bucket and image list the stack's images are copied from,
and the `s3://` `CodeUri` of any function packaged as a zip). `idp-cli publish` writes the image locations for the bundled extensions it builds, and `idp-feature-cli publish` writes them for any other extension, after building its images (see [Extensions whose functions are container images](#extensions-whose-functions-are-container-images)). The host resolves the Region by **lookup only** and fails
closed ("not available in `<region>`") when it's absent — it never derives a
bucket name, since bucket names are global and a guessed name could belong to
someone else.

Your artifacts must be **public-read** (the AWS Seller Ops review and the buyer's
CloudFormation both fetch them from outside your account), so the host needs no
seller-bucket grant to launch. `SellerBucketObjectArns` is only needed if you
keep a **private** artifacts bucket and want the host to still read `latest.json`
for update badges via a signed request.

> **Unadvertised features.** A catalog entry only adds a feature to the
> *available-to-install* list. A feature deployed directly via CloudFormation
> self-registers (its `RegisterFeature` custom resource writes to the
> `InstalledFeatures` table) and appears in the **Extensions** nav once
> installed — no catalog entry needed. Use this for private/internal features
> you don't want surfaced as installable to every admin.

### Nav visibility before install (`showInNav`)

A catalog feature that is **not yet installed** gets its own entry in the
**Extensions** side nav by default, with a badge. An Admin sees **Install** where
the extension's page offers an install button: an open-source extension the host
can install. Everyone else, and an Admin looking at an AWS Marketplace extension
(whose page asks for a subscription until its per-extension check says the
subscription is active) or at a release the host cannot install, sees **Not
installed**. Set
`showInNav: false` — in `feature.yaml` for OSS features, or on the entry in
`extensions-marketplace.yaml` for marketplace features — to keep it off the
nav until it's installed; it stays discoverable on the **Browse catalog** page
(`/features`). The two bundled reference samples set `showInNav: false` so
fresh deployments don't advertise them in the nav. Installed features always
get a nav entry regardless of this flag.

### Translating the catalog name and description

The extension catalog (**Extensions → Browse catalog**), the side navigation, and
the extension's page and help panel before it is installed show the
`displayName` and `description` from its catalog entry, so your extension's own
bundle cannot translate them (see [Optional: follow the web UI's language](#optional-follow-the-web-uis-language) for the text
inside your page). Give them in other languages with an optional `translations`
map, keyed by the language tag the web UI uses (`fr-CA`, `ko`), each with
`displayName`, `description` or both. In `feature.yaml` for an open-source
extension:

```yaml
displayName: "Test Set Generator"
description: |
  Generate labeled synthetic document test sets ...
translations:
  fr-CA:
    displayName: "Générateur de jeux de tests"
    description: |
      Générez des jeux de tests de documents synthétiques étiquetés ...
```

and the same `translations` map on the entry in `extensions-marketplace.yaml` for a
Marketplace extension. `idp-cli publish` copies it into the catalog entry (catalog
schema 1.2), and the host's `listCatalogFeatures` returns it as `translations`, a
list of `{ locale, displayName, description }`.

How the UI uses it:

- In French (Canada) it shows the `fr-CA` translation, else a bare `fr` one, else
  another `fr-*` one; a field the chosen translation lacks stays English. In English,
  and in a language you give no translation for, it shows the English.
- A translated name is shown for an installed extension too, in place of the English
  name its `RegisterFeature` custom resource registered, including as the title of the
  side-navigation section an extension declares with `nav`. Without one, the registered
  name is shown, as before.
- A host older than this release ignores the map and shows the English, so a release
  with translations installs on it unchanged.

The rules `idp-feature-cli validate` and `idp-cli publish` apply: a key is a language
tag (a lowercase language subtag, then optional subtags such as `-CA`); English tags
(`en`, `en-*`) are refused, because the English is the top-level text; only
`displayName` (at most 120 characters) and `description` (at most 1,500, half as much
again as the English limit, since a translation runs longer) are accepted; surrounding
whitespace is trimmed and an empty field is dropped. In `extensions-marketplace.yaml`,
which no schema checks, `idp-cli publish` stops on a malformed map rather than writing
a catalog without it. Write the French by the web UI's French (Canada) rules and
glossary (`src/ui/src/i18n/glossary.fr-CA.csv`): Quebec usage, `vous`, sentence case,
`’` and `« »`, and a no-break space before a colon. Keep a product name as it is, as
**PII Anonymization** does.

The text reaches users with the next publish of the catalog (for a bundled extension,
the next `idp-cli publish` of the host). Bump the extension's `version` when you add or
change translations, as for any other change to `feature.yaml`.

### Feature documentation (the "Learn more" link)

Each feature can expose a **Learn more** link, shown in its nav hover tooltip
and on its not-yet-installed page. It's driven by the manifest/catalog
`docsUrl` field, with a fallback:

- **OSS features** — write a markdown doc under `docs/extensions/<slug>.md` and
  set `docsUrl: extensions/<slug>` in `feature.yaml`. `make docs-deploy`
  publishes `docs/extensions/*.md` to the **Extensions** section of the docs
  site, and the UI resolves the slug to that published page. (The bundled Demo
  Extension is the worked example: [`docs/extensions/sample-document-status.md`](extensions/sample-document-status.md),
  `docsUrl: extensions/sample-document-status`.) An absolute `https://…` URL also works.
- **Marketplace features** — closed-source docs aren't in this repo's docs
  site, so omit `docsUrl` and the UI uses your `marketplaceListingUrl` (the AWS
  Marketplace listing already hosts usage instructions). If you'd rather link
  to your own hosted docs, set an absolute `docsUrl` in
  `extensions-marketplace.yaml`.

## 4. Build & publish artifacts

```bash
idp-feature-cli build ./my-feature                     # build + validate the UMD UI bundle
idp-feature-cli publish ./my-feature \                 # images + sam package + upload + latest.json + Launch URL
    --bucket-basename <bucket> --region us-east-1        # region appended automatically (matches `idp-cli publish`)
```

The bucket is created before anything is written to it if it does not exist yet,
with S3 Block Public Access on and the `EnforceSSLOnly` policy. A bucket that
already exists is used as it is.

`--public` makes the extension readable without credentials through one bucket
policy statement, `Principal: "*"` and `s3:GetObject` on
`[<prefix>/]extensions/<featureId>/*` and nothing wider, so publishing one
extension never makes another in the same bucket public. No object ACL is written:
buckets created with S3's default Object Ownership (`BucketOwnerEnforced`) refuse
them. On a bucket the publish creates, `--public` turns off only the two Block
Public Access settings a public policy needs (`BlockPublicPolicy` and
`RestrictPublicBuckets`), and object ACLs stay blocked. This account's default
artifacts bucket (no `--bucket-basename`) gets the same two settings turned off even
when it already exists, plus a `host/*` read statement for the host accelerator that
`deploy-pack --from-code` publishes there. On a `--bucket-basename` bucket that already
exists, Block Public Access is never changed, because that would also give effect to
any other public statement in its policy: if either of those two settings is on, the
publish stops before uploading anything and names them, and you turn them off on that
bucket yourself or publish to a new bucket. The grant persists: a later publish
of the same extension without `--public` leaves its `IdpPublicRead<hash>` statement
in place, so that version is readable too. To make the prefix private again, remove
that statement from the bucket policy, and, on this account's default artifacts
bucket, also the `PackPublicArtifactsRead` statement if an earlier release wrote it
with `extensions/*` among its resources: that statement grants read on every
extension in the bucket and is kept as it is, so that artifacts already published
under it stay readable. After uploading, the publish requests the
template with no credentials and stops before moving `latest.json` if that request is
refused, which is how account-level Block Public Access shows up. The grant needs
`s3:GetBucketPublicAccessBlock`, `s3:GetBucketPolicy` and `s3:PutBucketPolicy` on the
bucket, and on a bucket the publish creates or this account's default bucket also
`s3:PutBucketPublicAccessBlock`; `s3:PutObjectAcl` is no longer used.

- **OSS**: artifacts ride along with the accelerator's normal `idp-cli publish`;
  the catalog is regenerated and deployed into the host's ConfigurationBucket on
  the next stack create/update.
- **Marketplace**: publish once **per supported Region** (`--region` each time),
  with `--public` so the artifacts are readable by AWS Seller Ops and by
  CloudFormation in the buyer's account. Ensure every Region you published to has
  a matching entry under `regions:` in the catalog. `latestVersion` in the
  catalog is only a fallback — the `latest.json` your publisher writes is what
  customers actually see, so an extension release needs no host release.

### Extensions whose functions are container images

When the template names a container image (an `ImageUri` of the form
`${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:<key>>`, which is how every
function in the scaffold is written), `idp-feature-cli publish` builds and
delivers the images the same way `idp-cli publish` does for the bundled
extensions, with the same code:

1. It reads the template's `Metadata.IdpImage` records with the checkout's image
   inventory and builds one arm64 image per distinct image, into a local OCI
   layout under `<project>/.aws-sam/images/oci`, with the accelerator's image
   engine. An image is keyed in `images.json` by the template's directory
   (`<directory>/<key>`), as a bundled extension's is.
2. It writes the image bootstrap into the template: the inline code of
   `ImageBootstrapFunction`, the bucket it copies from, and the content-addressed
   key and SHA-256 of the image list. It replaces every `<IMAGE_DIGEST:<key>>`
   with the image's manifest digest.
3. It refuses to upload the template while it still holds any publish token, a
   digest token that names no image it builds, or an image that no token names.
   These checks run on every template, including one with no image, and they run
   first on the source template, with placeholders for the digests, so a template
   the publish could not complete is refused before the UI build, `sam package`
   and the image build. They run again on the template that is uploaded.
4. It uploads the layout to `<extension base>/<version>/images/` (every blob,
   then `images/manifests/sha256-<hex>.json`, then `images.json`), and only then
   the template.

The extension stack's `ImageBootstrap` then copies its images from there into its
own `ImageRepository`, exactly as for a bundled extension. Its role's read grant
is written as `<bucket>/<extension base>/*/images/*`, so it covers this version's
layout and every earlier version's, which an update reads to keep the previous
images for a rollback. With `--public` the layout is readable without credentials
along with the other artifacts, since it sits under the extension's prefix, so a stack
in another account can copy it.

What this needs:

- **A checkout of the accelerator.** The build reads the image inventory
  (`scripts/image_inventory.py`), the pinned base images
  (`images/base-images.lock.json`), the first-party packages a `requirements.txt`
  names (for example `idp_common_pkg[cfn]`), the bootstrap's source and the
  upgrade neutraliser's image source from it. By default that is the checkout the
  project is inside, and then `Metadata.IdpImage.source` is a path from the
  checkout's root and a first-party package is a path relative to the function's
  directory (`../../../lib/idp_common_pkg[cfn]`). `idp-feature-cli init` run
  inside the checkout writes those paths, and the bootstrap's `Stacks` entry, for
  the new project. A project that is not inside a checkout names one with
  `--platform-checkout` and uses the path rules in
  [Out-of-tree extensions](#out-of-tree-extensions-a-repository-of-their-own).
- **The checkout's `idp_sdk`** (`make setup`, or
  `pip install -e lib/idp_common_pkg -e lib/idp_sdk`, with both on one command
  so that pip never resolves `idp_common` from an index; see
  [Installing First-Party Packages Safely](dependency-confusion.md)). A
  non-editable install from the checkout (`pip install <checkout>/lib/idp_sdk`)
  counts too, when its files are byte for byte the checkout's.
  `publish` refuses an `idp_sdk` installed from another tree, because the images
  would then be built by one tree's engine and copied by another tree's
  bootstrap; `IDP_ALLOW_FOREIGN_FIRST_PARTY=1` turns the refusal into a note.
- **Docker with buildx**, as for `idp-cli publish` (`make setup-build-tools`).
  A Python image is assembled without running arm64 code, so any x86_64 or arm64
  host builds it.

The image build takes `idp-cli publish`'s flags, and each defaults from the same
environment variable when it is not given:

| Flag | What it does |
|---|---|
| `--platform-checkout PATH` | The accelerator checkout to build with. Default: `IDP_PLATFORM_CHECKOUT`, then the nearest checkout at or above the project. A named directory that is not a checkout is refused, rather than replaced by the one the search would find |
| `--remote-arm64-builder auto\|always\|never` | Where a `dockerfile`-recipe image (one whose Dockerfile runs arm64 build steps) is built when this host cannot run them: in an AWS CodeBuild arm64 build in the publishing account, staged in the publish bucket (`auto`, the default, or `IDP_REMOTE_ARM64_BUILDER`), always there, or never. See [Images whose build runs arm64 code](deployment.md#images-whose-build-runs-arm64-code-the-remote-arm64-builder) |
| `--third-party-sources` / `--no-third-party-sources` | Check the extension's images against the platform checkout's `third-party-sources.json` and publish the source of their third-party components under `<extension base>/<version>/sources/` with `SOURCES-MANIFEST.json`, the same step `idp-cli publish` runs ([Third-party sources](deployment.md#third-party-sources)). Default: on; `--no-third-party-sources` is for a developer publish. The publish fails, naming the image, when an image holds a component the spec does not list or lacks its licence files |
| `--python-index-url`, `--python-extra-index-url`, `--npm-registry`, `--node-mirror`, `--maven-mirror-url` | Package mirrors. `--npm-registry` also applies to the extension's own UI build |
| `--lambda-python-base-image`, `--lambda-java-base-image`, `--maven-image`, `--lambda-adapter-image`, `--buildkit-image`, `--registry-mirror PREFIX=REPLACEMENT` | Image overrides and registry mirrors. See [Dependency mirroring](dependency-mirroring.md) |

`IDP_SKIP_DOCKERFILE_IMAGES=1` is honoured as in `idp-cli publish`: the
`dockerfile`-recipe images are not built. An extension that uses one cannot then
be published at all, because its template would keep a digest token, so `publish`
refuses it before building or uploading anything. `publish-pack`,
`deploy --from-code` and `deploy-pack --from-code` take the same flags. All four
need the checkout's `idp_sdk`.

### The extension's third-party notice

An extension's third-party software is attributed the way the accelerator's is (see
[Third-party notices](deployment.md#third-party-notices)), in the same format:

```
THIRD-PARTY-LICENSES.txt                        beside ui-bundle.js, written by the UI build
/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt     in each of the extension's images, written by the publish
<extension base>/<version>/THIRD-PARTY-LICENSES.txt   the UI build's file, uploaded beside ui-bundle.js
<extension base>/<version>/third-party-inventory.json the images' and the UI's components, machine-readable
```

The UI build writes its file with the accelerator's Vite plugin, and records the
bundle's module graph with a second one. Add both to the extension's
`vite.config.ts`, as the bundled extensions do:

```ts
import moduleGraph from '<accelerator checkout>/src/ui/scripts/vite-plugin-module-graph.mjs';
import thirdPartyNotices, { extensionHeader } from '<accelerator checkout>/src/ui/scripts/third-party-notices.mjs';
// ...
plugins: [
  react({ jsxRuntime: 'classic' }),
  moduleGraph(),
  thirdPartyNotices({ header: extensionHeader(manifest.displayName), allowEmpty: true }),
],
```

The file's header is `The <display name> extension web UI includes the following
third-party software/licensing:`. `allowEmpty` lets a bundle whose libraries all come
from the host write the header alone. The build stops on a bundled package that
declares no licence, whose licence is AGPL, or whose choice of licences the plugin's
`ELECTIONS` does not settle. The publish sets `IDP_UI_MODULE_GRAPH` for the build, so
`third-party-inventory.json` lists exactly the packages whose code is in
`ui-bundle.js`; a UI build that records no graph is listed from its
`package-lock.json` instead, with the missing graph as a blocker, and a UI build that
writes no `THIRD-PARTY-LICENSES.txt` is a blocker too (the publish then uploads the
file it renders itself in its place). `ui-bundle.js` is uploaded as the build wrote it.

The images are read from the layout the publish just built, and each gets its file as
a last layer before the layout is uploaded, so the digests the template names include
it. The files say the extension's own code is under the accelerator's MIT-0 licence
unless `feature.yaml` says otherwise:

```yaml
license: the proprietary licence in this extension's LICENSE file
licenseFile: LICENSE   # optional; the default when `license` is set and LICENSE exists
```

A licence file in the extension's images whose bytes are identical to `licenseFile`
(relative to the extension's directory) is the extension's own: the notice names it
under `license` and does not list it as a third-party component. Only identical bytes
count, so a copy with a single byte or a line ending changed is still a blocker. Only a
licence file that no package, wheel, npm package, jar, rpm or dpkg package, vendored
library or `/licenses/` directory owns can match, so a dependency that carries the
same text keeps its attribution. `licenseFile` needs `license`. The rule is for the
extension's own licence: a `licenseFile` holding a standard licence text (MIT,
Apache-2.0 and the like) is refused, and a default `LICENSE` holding one turns the rule
off, so the publish lists every licence file as it would without it.

The extension's own Python packages (every `pyproject.toml` in the project, and any
`idp-` or `idp_` package) are first-party and not listed. An AGPL component or a
JavaScript package manager (npm, npx, corepack, yarn or pnpm) in an image fails the
publish whatever the settings.

`--third-party-notice off` (or `IDP_THIRD_PARTY_NOTICE=off`, the setting `idp-cli
publish` reads too) leaves the image files and the inventory out. Strict mode
(`IDP_THIRD_PARTY_NOTICE_STRICT=1`, and the default for `--public`; set it to `0` to
report blockers without failing) refuses a publish whose notice has a blocker (or
anything it could not read) before the images, the template and the UI bundle are
uploaded; the code zips `sam package` uploaded are already in the bucket.

### Out-of-tree extensions (a repository of their own)

An extension does not have to live in the accelerator's repository. A closed-source
extension, for example, is usually kept in a repository of its own, whose CI clones
the accelerator next to it or inside it (a gitignored `.platform-checkout/`, say).
The checkout is then inside the extension's repository, or beside it, rather than
around it, so the search for the checkout above the project finds nothing. Name it:

```bash
git clone --depth 1 --branch <release tag> \
    https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws.git \
    .platform-checkout
pip install .platform-checkout/lib/idp_common_pkg ".platform-checkout/lib/idp_sdk[terraform]" \
    .platform-checkout/lib/idp_feature_sdk          # one command; see dependency-confusion.md

idp-feature-cli publish features/my-ext --platform-checkout .platform-checkout \
    --bucket-basename <bucket> --region us-east-1
# or: export IDP_PLATFORM_CHECKOUT=$PWD/.platform-checkout
```

`publish-pack`, `deploy --from-code` and `deploy-pack --from-code` take the same
flag. The checkout supplies everything the build reads from a checkout; the project
supplies its own code. Which of the two a path belongs to is decided by one rule:

> In a project outside the checkout, every path in the template and in an image's
> `image.json` is relative to the **project directory** (the one holding
> `feature.yaml`), unless it starts with `${IDP_PLATFORM_CHECKOUT}/`, which makes
> it relative to the **checkout's root**, or with `${IDP_EXTENSION_ROOT}/`, which
> makes it relative to the **extension's repository** (see below). No path may
> lead outside its root.

| Where | Inside the checkout (bundled layout) | Outside the checkout |
|---|---|---|
| The template path, as `ImageBootstrap`'s `Stacks` names it | `feature-platform/my-ext/template.yaml` | `template.yaml` |
| `Metadata.IdpImage.source` of the extension's own code | `feature-platform/my-ext/feature-api` | `feature-api` |
| `Metadata.IdpImage.source` of code the checkout owns (the upgrade neutraliser) | `src/lambda/upgrade_neutraliser` | `'${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser'` (quoted: a `${...}` value cannot stand unquoted in a YAML flow mapping) |
| A first-party package in `requirements.txt` | `../../../lib/idp_common_pkg[cfn]` | `${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[cfn]` |
| An image's key in `images.json` | `my-ext/<key>` (the template's directory) | `<featureId>/<key>` (from `feature.yaml`, so a clone under another directory name keys its images the same) |

So the published `images.json`, its content-addressed key and the baked template
name no machine's checkout and come out the same wherever the checkout and the
project are; the image digests are the same as for the same code inside the
checkout. A relative first-party path that leads out of the project directory
(`../../lib/...`) is refused in a project outside the checkout, because from
there it points into the extension's own repository rather than into the
checkout the image is built from; name such a package through
`${IDP_EXTENSION_ROOT}/` instead. The
`${IDP_PLATFORM_CHECKOUT}` form replaces a git-URL pin of `idp_common`
(`idp_common_pkg @ git+https://...@<sha>`), which the image build refuses as a
direct reference: the package is built from the named checkout, so the checkout's
revision is the pin. `pip` also expands `${IDP_PLATFORM_CHECKOUT}` from the
environment, so the same line installs for a local test with the variable set.

A `dockerfile`-recipe image's `image.json` follows the same rule:

- `context.path` is relative to the `image.json`'s own directory and stays in it,
  so the build context is always the extension's;
- a named context in `contexts` is the project's (`"common"`), or the checkout's
  (`"${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg"`); each is the files git tracks
  there, as before;
- an `addFiles` entry's `context` is a file of the build context, or one file of
  the checkout (`{"to": "/idp/template.yaml", "context":
  "${IDP_PLATFORM_CHECKOUT}/template.yaml"}`), so an image can take a single file
  without making the whole checkout a context. In a checkout that is a git
  repository, a file git ignores is refused; a checkout without git (an unpacked
  archive) has no ignore rules to apply;
- an `addFiles` entry's `template` is a file in the `image.json`'s own directory
  that the publish writes into the image with each `{{ name }}` replaced by a pin:
  `date` (the latest commit date of the `huggingFaceModels` revisions, from the
  Hub), `source.repository`, `source.revision`, `hub.<model>`, `arg.<NAME>` (from
  `buildArgs`, else the Dockerfile's `ARG` default) and `pip.<package>` (the
  version the Dockerfile pins with `==`). A name the descriptor or the Dockerfile
  cannot supply is refused. The Strands Decider uses one for its
  `/licenses/MODIFICATIONS.md`.

The remote arm64 builder receives the same staged contexts, the checkout's among
them, so an image whose build runs arm64 code builds remotely from an x86_64 host
as it does for a bundled extension.

`idp-feature-cli init` run outside a checkout writes a project in this form. The
upgrade neutraliser block is written by the checkout's script, run from the
checkout the extension is published with:

```bash
python3 .platform-checkout/scripts/feature_upgrade_neutraliser.py --write \
    --template features/my-ext/template.yaml \
    [--platform-checkout .platform-checkout] \
    [--released-ref v1.2.0 ...] [--released-backer OldDeployerFunction ...]
```

Its targets are the template's current custom-resource functions plus those of each
`--released-ref` (a ref of the extension's own repository) and each
`--released-backer`, because the released versions of an out-of-tree extension are
not in the accelerator's tags. With neither, only the current functions are
targets, so name every released version an installed stack may still run. `--check` instead of `--write` fails while the block
is stale. `--platform-checkout` (or `IDP_PLATFORM_CHECKOUT`) must name the checkout
the script belongs to, so that the block and the function it builds come from one
release.

The neutraliser waits for every resource except those ordered after it: a custom
resource with `DependsOn: UpgradeNeutraliser`, and everything that depends on one.
The script reads those dependencies as CloudFormation will see them once SAM has
expanded the template, so it counts the `Globals` that apply to each SAM resource and
the dependencies SAM adds for a function's events: an `HttpApi` or `Api` event
(`ApiId`, `RestApiId`) makes the API depend on the function or state machine, as an
`S3` event does the bucket and a `Cognito` event the user pool, and an event that
names no API makes SAM create one (`ServerlessHttpApi`, `ServerlessRestApi`) that
depends on it. A function that reads a value from a custom resource that waits for
the neutraliser therefore takes its API with it, and the neutraliser does not wait for
the API, which would be a circular dependency.

The neutraliser's own function, role and log group must not depend on any custom
resource but `ImageBootstrap`, which delivers the neutraliser's image. A value under
`Globals.Function` reaches every function, the neutraliser's included, so a custom
resource read there would either close a cycle (if it waits for the neutraliser) or
be created, and act, before the neutraliser runs. The script refuses both, naming the
custom resource; move the value into the functions that read it. It records
`ImageBootstrap` in the block, under `Metadata.IdpUpgradeNeutraliser.CreatedBeforeIt`,
and the host contract test accepts it, and only it, as a new custom resource that
does not wait.

The host contract test also expands each extension template with the SAM translator
and fails on any dependency cycle, in this checkout and outside it, as
`scripts/tests/test_extension_template_cycles.py` does for every bundled template.
It uses the public API of `aws-sam-translator` and not cfn-lint, so it runs with
whatever cfn-lint version, if any, the extension's repository has. The translator
is declared by the SDK's `terraform` extra, so install `lib/idp_sdk[terraform]`
(below); without it the check stops and says what to install.
`make cfn-lint` reports such a cycle as `E3004`, except one through an
`AWS::Serverless::Api`: its SAM transform replaces a REST API's definition before
expanding, so the API never depends on its functions there, and the contract test is
the check that sees it.

A function whose package type changes from a released version, a zip function that
becomes a container image, is replaced by the update, and CloudFormation cannot replace
a resource with a fixed name: an update that keeps the function's `FunctionName` fails
with "CloudFormation cannot update a stack when a custom-named resource requires
replacing" and rolls back. Give such a function a new name, for example with an `-img`
suffix (`${MainStackName}-my-ext-refresher-img`), as the host gave its own functions that
became images (see [What changes name or value](migration-v0618-to-v070.md#what-changes-name-or-value)).
Anything that stores the old name or ARN must follow it. The same applies to a function
moved to a new logical id under its released `FunctionName`, because the new function
is created before the old one is deleted. The host contract test refuses both: in
this checkout against each bundled extension's release tags, and outside it against
the refs `IDP_EXTENSION_CONTRACT_RELEASED_REFS` gives the template. It compares names
as written, so write a fixed name the same way in every version.

#### What the extension's repository shares (`${IDP_EXTENSION_ROOT}`)

Several extensions in one repository usually share code and data that lives outside
any one project: a package at the repository's `lib/`, a trust bundle, a directory of
configuration. A path starting with `${IDP_EXTENSION_ROOT}/` names those. The
**extension root** is the top level of the git repository the project is in (the
project directory itself when it is in none); `--extension-root PATH` or
`IDP_EXTENSION_ROOT` sets it, and it must hold the project. Like the other two roots,
a path under it must stay inside it, and what is copied from it is what git tracks
there (or would track): a file or directory git ignores is refused, also when it
is reached through a link. A root that is not in a git repository has no ignore
rules, so there everything under the path is copied. Only a project
outside the checkout has one; inside the checkout the prefix is refused.

| What | How it is written | What the build does |
|---|---|---|
| A package of the repository, in `requirements.txt` | `${IDP_EXTENSION_ROOT}/lib/shared_pkg[extras]` | Builds a wheel of that directory (it must hold a `pyproject.toml`), with the checkout's pinned build backend, and installs it as a first-party layer, as for `${IDP_PLATFORM_CHECKOUT}/lib/...` |
| A package inside the project, in `requirements.txt` | `../ext_pkg` (relative to the function's directory) | The same, provided the path stays inside the project directory; one that leads out of it is refused |
| Files added to a python-recipe image | `Metadata.IdpImage.addFiles` (below) | Copies them into the image after its code |
| A named context or added file of a `dockerfile` image | `"${IDP_EXTENSION_ROOT}/shared"` in `contexts`, `{"to": ..., "context": "${IDP_EXTENSION_ROOT}/trust/bundle.json"}` in `addFiles` | As for the checkout's |

A package of the extension's own is named in every record by its spelling from its
root, never by where it is, and a name the resolver would otherwise look up on a
package index (the package's own distribution name included) is refused there, as a
checkout package's is. A package whose `pyproject.toml` takes the name of a checkout
package is refused.

A python-recipe image takes extra files with `addFiles` beside `source` and
`recipe`:

```yaml
UiDeployerFunction:
  Metadata:
    IdpImage:
      source: ui-deployer
      recipe: python
      addFiles:
        - to: /opt/trust/bundle.json
          context: '${IDP_EXTENSION_ROOT}/trust/bundle.json'
        - to: /opt/settings            # a directory: what git tracks in it
          context: settings            # relative to the project directory
```

`to` is an absolute path in the image, and `context` is a file or a directory of the
project, or of a named root, but not the whole of one (`.` is refused). They are added in one final layer, after the code, so
an image without `addFiles` is built exactly as before and keeps its digest. Every
function that pulls the same image must give the same list. An environment variable
that tells the code where a file is (`BUNDLE_PATH`) stays the function's own:
point it at the `to` path.

#### Checking an out-of-tree template against the host contract

`scripts/tests/test_feature_stack_host_contract.py` holds every bundled extension to
the host's contract: no import of an export this release changes, every import
exported by this host and the previous one, the image bootstrap copying exactly this
template's images, the bootstrap role reaching only its stack, the UI deployer
finding the host functions at run time and granted exactly the ones it calls, and the
neutraliser running last and changing only its targets. The same checks run on a
template outside the checkout. Install the checkout's packages first, the SDK with
its `terraform` extra, which brings the SAM translator the cycle check uses:

```bash
pip install .platform-checkout/lib/idp_common_pkg ".platform-checkout/lib/idp_sdk[terraform]" \
    .platform-checkout/lib/idp_feature_sdk          # one command; see dependency-confusion.md
IDP_EXTENSION_CONTRACT_TEMPLATES=$PWD/features/my-ext/template.yaml \
IDP_EXTENSION_CONTRACT_RELEASED_REFS=v1.2.0,v1.3.0 \
    python3 -m pytest .platform-checkout/scripts/tests/test_feature_stack_host_contract.py \
    -k "$PWD/features"
```

`IDP_EXTENSION_CONTRACT_TEMPLATES` takes absolute paths separated by `:`. For such a
template the bootstrap's `Stacks` must be the project-relative `template.yaml`, the
neutraliser's source `${IDP_PLATFORM_CHECKOUT}/src/lambda/upgrade_neutraliser`, and
each custom resource it declares that a released version (each ref of
`IDP_EXTENSION_CONTRACT_RELEASED_REFS` that holds the template) did not must wait for
the neutraliser, as a renamed one in this checkout must. `ImageBootstrap` is the
exception, because waiting would be a cycle: new to an extension whose released
versions were zip packages, it delivers the neutraliser's own image.

`IDP_EXTENSION_CONTRACT_RELEASED_REFS` takes one comma-separated list for every
template, or, for a repository whose extensions are tagged separately, `;`-separated
`<template path>=<ref>[,<ref>]` entries, one per template; an entry without `=` is the
list for any template no entry names, and `<template path>=` with no refs is a
template with no released version yet. A path is resolved from the working directory.
The run fails on a path that names no template in `IDP_EXTENSION_CONTRACT_TEMPLATES`,
and on a template that gets no refs because no entry names it and there is no shared
list:

```bash
IDP_EXTENSION_CONTRACT_RELEASED_REFS="features/my-ext/template.yaml=my-ext/v1.2.0,my-ext/v1.3.0;features/other/template.yaml=other/v0.4.0"
```

Host imports are counted on the parsed template, so the words `Fn::ImportValue` in a
description are not an import, and both spellings of a real one are.

The least-privilege check finds the host functions a deployer calls by reading the
names its code directory spells as string literals (`"register-feature"`), so
name each one that way, in the deployer's own directory: a name built at run time,
or a call made from a shared package outside that directory, is not seen, and the
check would then accept a grant too narrow for it.

### Iterate one extension against a running host (`deploy`)

To push a single extension from source into an **already-running** host stack —
without redeploying the whole accelerator or clicking the console Launch URL —
use `idp-feature-cli deploy` (the per-extension analogue of `idp-cli deploy`):

```bash
# A) From source — publish then deploy (the inner dev loop):
idp-feature-cli deploy --from-code ./my-feature \
    --host-stack-name IDP-FeaturePlatform
# --region defaults to the AWS session region (like `idp-cli deploy`)
# --bucket-basename defaults to idp-accelerator-artifacts-<account>-<region>
# --wait (opt-in) blocks until the feature stack reaches a terminal state

# B) From an already-published template — no rebuild (the feature bucket is
#    parsed from the URL unless --bucket-basename is given):
idp-feature-cli deploy \
    --template-url https://<bucket>.s3.<region>.amazonaws.com/extensions/<id>/template.yaml \
    --host-stack-name IDP-FeaturePlatform
```

`--from-code` and `--template-url` are mutually exclusive (mirroring
`idp-cli deploy`'s `--from-code` / `--template-url`); pass exactly one.

The default `idp-accelerator-artifacts-<account>-<region>` bucket is used only if
your account owns it. If a bucket of that name belongs to another account,
`publish`, `publish-pack`, `deploy-pack`, `deploy --from-code` and
`seller-service publish-endpoint` stop with an error naming the bucket and upload nothing; see
the [feature SDK README](../lib/idp_feature_sdk/README.md).

> The `--from-code` path requires the **AWS SAM CLI** (`sam`) on `PATH`: both
> `publish` and `deploy --from-code` run `sam build` + `sam package` to rewrite
> the template's Lambda `CodeUri:` paths to `s3://...` (CloudFormation runs the
> SAM transform server-side when deploying via TemplateURL and rejects local
> paths). For a template whose functions are container images it also needs
> Docker with buildx, because it builds them
> ([Extensions whose functions are container images](#extensions-whose-functions-are-container-images)).
> The `--template-url` path needs neither SAM nor Docker.

Because CloudFormation runs that transform through a change set, the identity that
deploys needs `cloudformation:CreateChangeSet` on the transform's own ARN,
`arn:<partition>:cloudformation:<region>:aws:transform/Serverless-2016-10-31`, as
well as on the feature stack. A role scoped to stack ARNs alone is refused within
seconds of the create, and with `--wait` the deploy stops with that refusal.

Where the deploying identity cannot create the feature's resources itself, pass the
host stack's CloudFormation service role with `--role-arn`, as `idp-cli deploy
--role-arn` does for the host, and the host's `--permissions-boundary-arn` if that
role requires one on every role it creates (the role in
`iam-roles/cloudformation-management/` does). CloudFormation then creates, updates
and deletes the feature stack with that role. The identity running the command
still reads the host's `/idp/<host>/ContractVersion` itself, so it needs
`ssm:GetParameter` on `parameter/idp/<host>/*` as well as `iam:PassRole` of the
service role; the `PassRolePolicy` that the example role's stack creates grants
both. See [Permissions to install an extension](#permissions-to-install-an-extension).

With `--from-code` it publishes the feature (version-free layout, version +
artifact-prefix tokens baked into the template); either way it then
create-or-updates the feature stack
`<host-stack-name>-feature-<feature-id>` — the same name the host's
`getFeatureLaunchUrl` resolver uses for a console install, so re-running it
upgrades that stack in place rather than creating a duplicate (override with
`--stack-name`). The template's `RegisterFeature` custom resource runs on every
deploy, self-registering the feature and copying its UI bundle into the host's
WebUIBucket — exactly as a console install does. This is the recommended inner
loop when developing an extension against a live deployment.

#### Template parameters (`--parameters`)

`deploy` and `deploy-pack` take the template's parameters with the same option as
`idp-cli deploy`, `--parameters key=value,key2=value2`, read by the same parser
(`idp_feature_sdk/parameters.py`, a byte-identical copy of
`idp_cli/parameters.py` that a test keeps in step). The grammar is the one
[`idp-cli deploy --parameters`](./idp-cli.md) describes: a new pair starts at a
comma or whitespace followed by `key=`, so a value may contain commas and `=`
signs, and text the parser cannot read as a pair is printed rather than dropped.
There is no file form, as `idp-cli` has none.

```bash
idp-feature-cli deploy --template-url <url> --host-stack-name IDP-FeaturePlatform \
    --parameters "CoreWorkflowsIamApiUrl=https://api.example.com/v1,CoreWorkflowsIamApiId=abc123"
```

- **Each key is checked against the template before anything is submitted.** A
  key the template does not declare is refused, and the message lists the keys it
  does take. For `deploy` the template is the extension's (the local one with
  `--from-code`, so a mistyped key costs no publish); for `deploy-pack` it is the
  wrapper. `deploy` also refuses `MainStackName`, `FeatureBucket` and
  `HostValueSource`, which it sets itself from `--host-stack-name`, the artifacts
  bucket and the host.
- **A `--parameters` value wins over the command's own option for the same key**,
  as it does in `idp-cli deploy`: `--parameters LogLevel=DEBUG` overrides
  `--log-level`, and on `deploy-pack` `--parameters AdminEmail=...` overrides
  `--admin-email`.
- **An update keeps every parameter it is not given.** When the stack exists, each
  parameter the stack has that the command does not set is submitted with
  `UsePreviousValue`, which is what `idp-cli deploy` does for the main stack and
  what the console's update does. This includes `--log-level`,
  `--feature-display-name` and `--permissions-boundary-arn` when they are left off.
  A parameter the new template adds takes its default, and one it removes is left
  out. One consequence to know: when a new release of an extension changes a
  parameter's default (a pinned model revision, for example), an update keeps the
  value the stack has, as `idp-cli deploy` does for the main stack. Pass the
  parameter with `--parameters` to take the new value.
- **`deploy-pack` differs in two ways.** A wrapper parameter whose value is still
  the default of the wrapper the stack runs, where the new wrapper has a different
  default, takes the new default. That is how the publish-baked bucket, prefix and
  `FeatureVersion` move to a republished pack. The rule cannot tell such a value
  from one set to the same text, so a value equal to the old default follows the
  new one. The old defaults are read with `cloudformation:GetTemplateSummary`, and
  the update is refused, naming that permission, if they cannot be read, rather than
  quietly not upgrading. And `HostStackName`, derived from `--stack-name` on a
  create, keeps the stack's value on an update unless `--parameters` sets it.
- **A NoEcho value is never printed.** The parameter list the command logs shows
  `(NoEcho, set)` for it and `(previous value kept)` for a kept one.

`idp-cli upgrade reapply-extensions` re-applies the template a stack already runs
with every parameter at its previous value, so with the template unchanged it
submits exactly what `deploy` submits for the parameters `deploy` does not manage.
The parameters an extension's registration records (the stack's own, with NoEcho
ones by key only) are read from the stack by its `RegisterFeature` custom
resource, so they include the values given with `--parameters`.

### Terraform hosts (`--terraform`)

A host deployed with Terraform (see [Terraform Deployment](terraform.md)) runs
extensions as Terraform modules, one per extension, each with a root configuration
and state of its own beside the host's. Nothing on that path calls CloudFormation
when the host's label stack is off, so it works in an account that denies
`cloudformation:*`.

**Publishing the module.** `idp-feature-cli publish --terraform` (and
`deploy --from-code --terraform`) translates the extension's template with the
accelerator's translator (`python -m idp_tf.cli --extension`, in
`terraform/translator/`) and uploads the module beside the template's artifacts:

```text
<extension base>/<version>/terraform/<featureId>-terraform-<version>.zip
<extension base>/<version>/terraform/<featureId>-terraform-<version>.zip.sha256
<extension base>/terraform/latest.json      {"version", "moduleUrl", "sha256"}
```

The source template is translated first, offline, so an extension the translator
cannot express is refused, with a message naming the resource, before anything is
built or uploaded; the module that is published is translated from the baked,
packaged template that is published beside it. The translator comes from the
accelerator checkout the image build uses: `--platform-checkout`, then
`IDP_PLATFORM_CHECKOUT`, then the checkout the project is inside (see
[Out-of-tree extensions](#out-of-tree-extensions-a-repository-of-their-own)). The
module is the template with these differences:

- `HostValueSource` is fixed to `ssm`. Every host value is an
  `aws_ssm_parameter` data source over `/idp/<MainStackName>/<Name>`, and the
  export branch of each pair, with every condition built on `HostValuesFromSsm`,
  is folded away, so the module names no export. Terraform reads a data source
  on every plan, so a re-apply picks up a host value that has changed since, with
  no other step; a CloudFormation stack picks it up only on an update that changes
  the text carrying the reference, which the `idp-cli` re-apply does by pinning it
  to the parameter's version (see
  [When a host update changes a host value](#when-a-host-update-changes-a-host-value)).
- The custom resources, the image bootstrap and `RegisterFeature` among them, run
  through the custom-resource bridge, as the host module's do. So the extension
  registers with the host inside the apply, through the same handler and the same
  host function as a CloudFormation install, and the image bootstrap copies the
  extension's images from its published layout into its own repository.
- The upgrade neutraliser and its role, function and log group are left out, as
  the host module leaves out the host's: they stop the Deletes a CloudFormation
  update sends a renamed custom resource, and Terraform sends none.
- There is no label stack. The registration records the stack id the bridge
  sends, `arn:<partition>:cloudformation:<region>:<account>:stack/<name>/terraform`,
  which names no stack, and its `artifact` carries `"deployer": "terraform"` and no
  parameters, which are in the extension's Terraform root configuration (a host
  before this release drops the field).

**Workflow API service principals.** An extension that declares
`workflowServiceRoles` registers its calling roles as `workflowServicePrincipals`
(see [Workflow API: who the caller is](workflows-api.md#who-the-caller-is)). For a
CloudFormation install the host checks each role against the registering stack's
`AWS::IAM::Role` resources with `cloudformation:ListStackResources`. A Terraform
install has no stack to list, so a host deployed with Terraform checks the names
that the extension's own module gives its roles instead:

- the deployment, the `<name>` in the `/terraform` stack id above, must be
  `<host>-feature-<featureId>`, the name `deploy --terraform` and the web UI give an
  install of that extension on that host, and the stack id must be in the host's
  own partition, Region and account;
- each role must be in that partition and account and have the name the module
  generates for a role of the extension's top-level template:
  `<name>-<LogicalId>` cut to 55 characters, then `-` and the first 8 hex digits of
  the MD5 of `<name>-<LogicalId>-<region>`, or, for a role the template retains on
  delete, the same pair cut to 44 characters with the hash and the role's creation
  time after it. When the logical id is whole in the name, the host recomputes the
  hash and compares it. The text after `<name>-` must hold no hyphen, so a role of
  a nested module is not accepted, as the stack check does not find a role of a
  nested stack, and neither is a role of another deployment whose name starts with
  this one's, unless that role's name was cut short before its next hyphen. That
  is possible only for an extension whose `featureId` is this one's followed by `-`
  and a part long enough to reach the 55-character cut, and the hash of a cut name
  cannot be checked;
- the service roles requested are within the catalog entry's
  `workflowServiceRoles`, and a registration with no catalog list is stored
  `pending` for an Admin to approve, exactly as for a CloudFormation install.

A failed check rejects the whole registration, and the apply fails with a message
naming the role or the stack id and what it needed. To fix it, install the extension
under its default name (`deploy --terraform` without `--stack-name`), leave
`RoleName` unset on each nominated role, and declare those roles in the extension's
top-level template.

An IAM role's name cannot be changed, so a role created under any other name, such
as one of another workload or of the host, can never be registered for an extension
this way. The roles the check accepts are the ones the extension's own deployment
generates, as the stack check accepts the roles of the extension's own stack for a
CloudFormation install, apart from the cut-name case above. The two checks differ in what a principal who sends the
registration itself would need to defeat them: the stack check accepts any role that
principal puts into a CloudFormation stack it then names, and the name check any role
it creates under the generated name with `iam:CreateRole`, without CloudFormation.
Neither binds the registration to the principal that sends it, and the catalog entry,
or an Admin's approval for an extension with no catalog list, decides which service
roles an extension gets. Keep `lambda:InvokeFunction` on the host's
`<host>-fp-register-feature`, and `iam:CreateRole` on `<host>-feature-*` names, to
the identities that install extensions. A host deployed with CloudFormation does not
accept the name check: it rejects a `/terraform` registration that names service
principals, with a message saying to install the extension with CloudFormation, so
every registration on such a host is still held to the stack check.

**Deploying.** `idp-feature-cli deploy --terraform` installs or updates one
extension:

```bash
# A published extension (the module its latest.json pointer names):
idp-feature-cli deploy --terraform \
    --template-url https://<bucket>.s3.<region>.amazonaws.com/extensions/<id>/template.yaml \
    --host-stack-name <host> --region <region>

# From source: publish with the module, then deploy it
idp-feature-cli deploy --terraform --from-code ./my-feature --host-stack-name <host>

# Uninstall: terraform destroy in the extension's root configuration
idp-feature-cli deploy --terraform --destroy \
    --template-url https://.../extensions/<id>/template.yaml --host-stack-name <host>
```

It finds the host by `/idp/<host>/ContractVersion` alone (`ssm:GetParameter`) and
refuses a host that does not publish it. It writes a root configuration in
`./idp-feature-terraform/<host>-feature-<id>` (`--terraform-dir` to choose another),
the same name a CloudFormation install gives the stack: `main.tf` with the provider
and the `module "idp"` block, `terraform.tfvars` with `MainStackName`,
`FeatureBucket`, any of `--feature-display-name`, `--log-level` and
`--permissions-boundary-arn` the module declares, and each `--parameters` value
mapped onto its module variable through the module's `idp-terraform.json`, as
`idp-cli deploy --terraform` maps a host's; and the module zip, checked against
its sha256 and extracted into `.idp-module/`. A `--parameters` name the module
does not declare is refused with the names it does take. The values are also
recorded by CloudFormation name in `idp-cli-parameters.json` beside
`terraform.tfvars` (owner-readable only, as both hold any NoEcho value), and a
later deploy from the same directory keeps each recorded value it is not given,
as a CloudFormation update keeps a parameter's previous value; the command prints
the names it kept. A directory written before that record keeps the values in its
`terraform.tfvars`. It then runs `terraform
init`, `plan` and `apply`, and refuses a plan that deletes or replaces a resource
holding data (`--terraform-allow-replace-stateful` applies it). The state is
`terraform.tfstate` in that directory, an object in a bucket you own with
`--terraform-state s3://<bucket>/<key>` (and `--terraform-lock-table <table>` to
lock it), or, with `--terraform-state runner`, where the host's extension Terraform
runner (removed in 0.7.1) kept it (below); in every case it is apart from the host's. `--terraform-bin tofu` runs
OpenTofu. `--role-arn` is refused, because there is no CloudFormation service role
to use: the deploying identity creates the extension's resources itself, so it
needs what a CloudFormation service role would, plus `ssm:GetParameter` on
`arn:<partition>:ssm:<region>:<account>:parameter/idp/<host>/*`, which it uses for
the host read and Terraform uses for each value. Re-running the command updates
the extension in place;
`--destroy` removes from state whatever the template retains, then runs `terraform
destroy`, whose Delete of `RegisterFeature` unregisters the extension and removes
its UI bundle.

`idp-feature-cli deploy-pack --terraform` deploys a pack as two root
configurations under `--terraform-dir` (default `./idp-feature-terraform/<stack
name>`): the host module in `host/`, through `idp-cli deploy --terraform` with the
label off and `EnableFeaturePlatform=true` (`--host-module-url`, or the pointer
beside `--host-template-url`), then the pack's extension module in `extension/`.
The wrapper template itself is not used, so its own parameters do not apply, and
`--parameters` go to the host module, which refuses a name it does not declare
and keeps the previous value of each parameter it is not given, as `idp-cli deploy
--terraform` does.

**Managing an extension in the runner's state (`--terraform-state runner`).** The
extension Terraform runner, an ECS Fargate task that a host deployed with
`EnableExtensionTerraformRunner=true` ran from its web UI, was removed in 0.7.1; the
product no longer bundles a Terraform binary. Such a host keeps the runner's state
bucket and publishes it as `/idp/<host>/ExtensionTerraformStateBucketName`, and
`--terraform-state runner` is how an extension the runner installed is updated and
uninstalled now. With it the command keeps the extension's state where the runner
kept it: `s3://<that bucket>/extensions/<host>-feature-<id>/terraform.tfstate`, with
S3-native locking and the host's `CustomerManagedEncryptionKeyArn` as `kms_key_id`.
It tags every resource `idp:extension-runner=<host>`, as the runner did, so a plan
does not remove the tag from what the runner created, and after an apply it writes
the module it applied beside the state (`installed-module.zip`, with its sha256 and
`FeatureBucket` as metadata), which its next update reads for the plan guard and its
uninstall reads to destroy with. The web UI's generated configuration and command use
the same location, so a pipeline and this command can each update or uninstall what
the other, or the runner, installed. Prefer the command for an extension the runner
installed: a plain `terraform apply` of the generated configuration does not update
`installed-module.zip`.

- A directory that holds a state of its own (a local `terraform.tfstate`, or a
  `backend.tf` naming another location) has it moved to the runner's location with
  `terraform init -migrate-state -force-copy` on its next deploy, and a local file
  left behind is renamed `terraform.tfstate.before-move`. Only `--terraform-state
  runner` moves a state, because only it first checks that the destination holds
  none: with `--terraform-state s3://<bucket>/<key>` naming a location other than the
  directory's, `terraform init` refuses the changed backend as Terraform itself does,
  and the state stays where it is until you move it.
- A deploy is refused when both the directory and the runner's location hold a state,
  so neither is copied over the other.
- The extension's roles get the permissions boundary the runner put on every role it
  created, which the host publishes as `/idp/<host>/ExtensionTerraformPermissionsBoundaryArn`
  (the host's `PermissionsBoundaryArn`, or, when it has none,
  `ExtensionRoleBoundaryPolicy`, which the host keeps). The deploy needs no
  `--permissions-boundary-arn` for that; one that names a different ARN is refused,
  because it would replace the boundary on roles the runner made. A host that
  publishes the state bucket but not the boundary is refused too, rather than letting
  the plan remove the boundary from those roles.
- A deploy from a new directory against a runner state updates it, with the recorded
  module installed first so the plan guards what it protects.
- A deploy that finds no state in either place, for an extension the host's
  registration already lists, is refused: it was installed with CloudFormation or from
  another directory, and a new plan would install it a second time. This reads the
  host's own parameter
  `arn:<partition>:ssm:<region>:<account>:parameter/<host>/feature-platform/installed-features-table`
  (`ssm:GetParameter`; it is outside the `/idp/<host>/` contract) and the table it names
  (`dynamodb:GetItem`), and is refused, not guessed, when either cannot be read; the
  refusal prints the parameter's ARN.
- `--destroy --terraform-state runner` destroys a runner state from any directory,
  writing the configuration from the recorded module when the directory holds none,
  and removes the record, the emptied state and its lock file; in a directory that
  still holds its own state it destroys that one there.
- A runner state with no managed resources in it (one an uninstall emptied) counts as
  no state in each of these decisions, and one that cannot be read as a Terraform
  state is refused rather than read as empty.

The identity running it needs, beyond what the install needs: Terraform or OpenTofu
1.10 or later (for `use_lockfile`); `ssm:GetParameter` on
`arn:<partition>:ssm:<region>:<account>:parameter/idp/<host>/ExtensionTerraformStateBucketName`,
`.../parameter/idp/<host>/ExtensionTerraformPermissionsBoundaryArn` and
`.../parameter/idp/<host>/CustomerManagedEncryptionKeyArn` (all inside the
`parameter/idp/<host>/*` grant the install already needs); `s3:GetObject`, `s3:PutObject`,
`s3:DeleteObject` and `s3:ListBucket` on the runner's bucket under
`extensions/<host>-feature-<id>/` (the state, its `.tflock` lock file and the module
record); `kms:Encrypt`, `kms:Decrypt` and `kms:GenerateDataKey` on the host's key; and, for the
check that an extension with no state is not already installed, `ssm:GetParameter` on
`arn:<partition>:ssm:<region>:<account>:parameter/<host>/feature-platform/installed-features-table`
(outside the `parameter/idp/<host>/*` grant) and `dynamodb:GetItem` on the table it names.
When that check runs and either cannot be read, the deploy is refused rather than
guessed.
A host that does not publish the state bucket (one deployed with
`EnableExtensionTerraformRunner=false`) refuses `--terraform-state runner`, naming the
parameter.

The parameter record, `idp-cli-parameters.json`, lives in the root configuration
directory, so the values are kept only
by deploys from that directory.

**What translates.** Every extension in this repository translates: the
`--extension` translation of each `feature-platform/*/` directory holding
`feature.yaml` is checked on every pull request (`terraform/translator/tests/
test_extension.py`), and `make terraform-check` validates each module with the
pinned Terraform and OpenTofu releases and mock-plans it with the Terraform ones. The translation refuses,
naming the resource or the place, rather than writing a module that would not
work:

- a template with no `HostValueSource` parameter, or one that does not allow
  `ssm`: it reads exports only, which a Terraform host does not have. Every
  extension of 0.6.18 or earlier is one;
- an `Fn::ImportValue` left outside the host-value pair;
- any dynamic reference other than a whole property value that is one
  `{{resolve:ssm:<name>}}` with no version (`ssm-secure`, `secretsmanager`, a
  reference inside a longer string, or one inside a state machine definition);
- a resource type with no mapping to the `hashicorp/aws` provider. The in-tree
  templates that are not extensions show both kinds of refusal:
  `feature-platform/main-stack-extensions/` (the host's own nested stack) and
  `feature-platform/seller-entitlement-service/` (a seller-side service, which also
  has an `AWS::Logs::MetricFilter`, a type with no mapping) are not extensions and
  are not translated as one.

To see whether a template of your own translates, run the translator over it from
a checkout: `PYTHONPATH=terraform/translator python3 -m idp_tf.cli
<template.yaml> --offline --extension --survey --out /tmp/module` lists every
failure instead of stopping at the first.

**What has been measured** (December 2026, in a development account, us-west-2).
A Terraform host with its label stack off, publishing the Parameter Store set. Two
extensions were taken through the whole cycle with `deploy --terraform`:
`sample-feature` (42 resources) and `confbench-testset` (88 resources, with a Step
Functions state machine and an HTTP API). Each was installed, updated (a changed
display name and log level, which re-registered the extension; and a republished
module) and uninstalled. The credentials were those of a role whose own policy
denies `cloudformation:*`; a probe confirmed that CloudFormation and Cloud Control
calls were refused and that STS and S3 calls were not. After each install and
update, a `terraform plan` was empty. Each extension was registered in the host's
`InstalledFeatures` table with the `/terraform` stack id. Its UI bundle was in the
host's web bucket and its images in its own repository. Its API function answered
from the host's tables, and its HTTP API refused an unauthenticated call. After
each uninstall the registration and the bundle were gone and nothing named after the
extension was left. CloudTrail recorded no CloudFormation or Cloud Control event,
refused or not, by any session of that role apart from the probe's two, or by any
role of the host or the extensions. Not covered: `deploy --from-code --terraform`
and `deploy-pack --terraform` were not run against AWS (their publishing step was
run with ordinary credentials), and the extensions' features were not driven beyond
those calls.

**Limits.**

- An extension that registers Workflow API service principals can be installed
  this way only on a host deployed with Terraform, under its default name and with
  roles named by its own module (see "Workflow API service principals" above). On a
  host deployed with CloudFormation, install it with CloudFormation.
- `deploy --terraform --template-url` refuses a module pointer that names another
  version than the extension's `latest.json`, which is what a later `publish`
  without `--terraform` leaves; publish again with `--terraform`, or name the
  module with `--module-url`.
- An extension's upgrade is planned against the protected resources of both the
  installed module and the new one, so a resource holding data that the new
  release drops is not deleted unless `--terraform-allow-replace-stateful` is
  given.
- On a Terraform host the web UI does not use CloudFormation either. It shows the
  root configuration this command writes, with the module block pointing at the
  published zip and its sha256 (`?checksum=sha256:<hex>`) instead of a local copy,
  for a pipeline of your own, with the `terraform` commands and this command filled
  in (see
  [Extensions on a Terraform host](feature-platform.md#extensions-on-a-terraform-host)).
  It is generated by `IDPClient.terraform.host_extension_configuration`
  (`lib/idp_sdk/idp_sdk/_core/extension_terraform_host.py`), from the same renderer
  as `deploy --terraform`. The SDK still has the methods the extension Terraform
  runner applied a module with (`host_extension_apply`, `host_extension_destroy`,
  `host_extension_refusal_command` and `host_extension_state_holds_resources`), but
  nothing in the product calls them since the runner was removed in 0.7.1. On a host
  that had the runner, the configuration and this command with `--terraform-state
  runner` manage an extension in the state the runner kept (see **Managing an
  extension in the runner's state** under
  [Terraform hosts](#terraform-hosts---terraform) above). `--terraform-use-lockfile` locks an S3
  `--terraform-state` with S3-native locking instead of a table.

How the catalog reaches the host: `idp-cli publish` writes a single
`catalog.json` (merging both `extensions-*.yaml` files) under `config_library/`;
at deploy time it is copied into the stack's own ConfigurationBucket, and the
host reads it at runtime with one `GetObject` — no bucket listing, no
artifacts-bucket dependency post-deploy. See
[Feature Platform → Catalog & discovery](feature-platform.md#catalog--discovery).

## 5. Local end-to-end test (no real Marketplace)

Use the standalone marketplace-simulator (shipped separately from the OSS repo)
to exercise the Subscribe → Install → Active flow without a real listing:

1. Deploy/run the simulator and note its endpoint.
2. Publish with simulator registration:
   ```bash
   idp-feature-cli publish ./my-feature \
       --bucket-basename <bucket> --region us-east-1 \
       --register-with-simulator <simulator-endpoint> \
       --simulator-product-code <product-code>
   ```
3. Deploy the main stack with `EnableFeaturePlatform=true`,
   `FeaturePlatformSimulatorEndpoint=<simulator-endpoint>`, and the
   `FeaturePlatformSubscriptionMode` matching the API your simulator implements
   (`marketplace-live` for `SearchAgreements`, `marketplace` for
   `GetEntitlements`).
4. Open the IDP web UI — your feature appears under **Extensions**.

With `FeaturePlatformSubscriptionMode=auto` OSS features skip the subscription
step entirely and go straight to **Install**.

### Seeding a simulator with an IAM-authorized control endpoint

A simulator may serve `/admin/*` and `/buyer/*` only through a Lambda function URL
with `AuthType: AWS_IAM`, its **control endpoint**, and refuse them on its public
endpoint with HTTP 403 and `{"__type": "ControlPlaneNotServedHere"}`.
`idp-feature-cli` signs its simulator calls for such an endpoint with SigV4 for
service `lambda`, in the Region the URL names, using the AWS credentials it runs
with (the usual environment, profile and role chain):

- `deploy --from-code` seeds the feature's product through the control endpoint
  named by `IDP_SIMULATOR_CONTROL_ENDPOINT`, or else by the host's
  `FeaturePlatformSimulatorControlEndpoint` parameter, or else by the host's
  `/idp/<host>/FeaturePlatformSimulatorControlEndpoint` value (contract revision
  5, read with `ssm:GetParameter`; a read that is refused counts as unset). With
  none of them set it calls
  `FeaturePlatformSimulatorEndpoint` unsigned, as before, and when that endpoint
  refuses with `ControlPlaneNotServedHere` it prints which of the two to set.
- `publish --register-with-simulator <url>` signs when `<url>` is a function URL,
  so pass the control endpoint there. A local simulator URL is called unsigned.

Only an `https` Lambda function URL is ever signed; a control endpoint that is
anything else (a local simulator) is called unsigned, with a line saying so. The
calling identity needs `lambda:InvokeFunctionUrl` and `lambda:InvokeFunction` on
the function behind the URL. A signed call that is refused (HTTP 403) prints that
requirement; missing credentials skip the seed with a message, and neither fails
the deploy. The signer (`idp_feature_sdk.simulator_auth`) logs no header,
signature or credential, and drops the DEBUG records of botocore's `botocore.auth` logger while
it signs, because at DEBUG that logger writes the canonical request, session token
included. The host's own Unsubscribe call uses the same signer; see
[A simulator with an IAM-authorized control endpoint](feature-platform.md#a-simulator-with-an-iam-authorized-control-endpoint).

### Simulator fidelity contract

The simulator's job is to fail the way AWS fails. Where it diverges, it doesn't
just under-test — it *actively certifies* designs that break in production, and
it does so in the silent direction: green in dev, silently denying every customer
in prod.

The canonical example, and the reason this section exists: a simulator that makes
**`GetEntitlements` succeed for a buyer-side caller reproduces the opposite of
real behavior.** Against real AWS, that call returns HTTP 200 with
`{"Entitlements": []}` — never an error — because it is a seller-side API *and*
because entitlement records exist only for SaaS **Contract** products (a
usage-based SaaS Subscription has none). An entitlement gate built and "verified"
against a generous simulator therefore denies every real customer while logging
nothing.

A faithful simulator should implement, in priority order:

1. **Buyer-side `marketplace-agreement:SearchAgreements`** — the API the host
   actually calls in production (`marketplace-live`). Response shape:
   `agreementViewSummaries[].{agreementId, status, startTime, endTime,
   proposalSummary.resources[].{id, type}, proposalSummary.offerId}` with
   `status` in `ACTIVE | CANCELLED | …`. Point the host at it with
   `AWS_ENDPOINT_URL_MARKETPLACE_AGREEMENT` (botocore derives that name from the
   service model, so no client code is needed). Without this, `marketplace-live`
   has no development coverage at all.
2. **Filter-combination validation.** Real `SearchAgreements` rejects
   unsupported combinations with `ValidationException` ("Provided combination of
   filters is not supported"), which is a genuine failure mode worth reproducing.
   The combination the host uses is `PartyType=Acceptor` +
   `AgreementType=PurchaseAgreement` + `ResourceIdentifier=<productId>` +
   `Status=ACTIVE`.
3. **`ResourceIdentifier` keys on the product ENTITY id** (`prod-…`), not the
   product code. A simulator that only models product codes cannot serve this
   filter — which is why catalog schema 1.1 carries `productId` separately.
4. **Pricing model on product registration.** `POST /admin/products` should
   accept the pricing model (`FREE` / usage-based / contract) and offer terms,
   because that is what determines whether entitlements exist at all.
5. **Honest `GetEntitlements`.** Return 200-with-empty-list for a product
   registered as usage-based/no-contract, and for any caller that is not the
   registered seller account. This turns the simulator from a trap into a
   teaching tool: a developer who builds a `GetEntitlements` gate sees it fail in
   dev exactly as it would in prod.
6. **Separate buyer and seller identities.** The structural fact behind all of
   the above: seller-side APIs are signed by the seller account, buyer-side by
   the buyer. Conflating them is what makes divergence 5 possible.
7. *(Optional)* **Discovery API** — `GetListing` / `GetOffer` / `GetOfferTerms`.
   This is how a developer confirms product identity and pricing model without
   guessing, and it is cheap to stub.

To check any of this against real AWS from a buyer account, read-only:

```bash
scripts/marketplace/verify_entitlement.sh <productCode> <productId> [listingId]
```

It runs the seller-side and buyer-side calls side by side with a positive
control, so "empty because not subscribed" is distinguishable from "empty because
the API can never answer this".

## Reference

- [Feature Platform overview](feature-platform.md)
- [`idp_feature_sdk` README](../lib/idp_feature_sdk/README.md) — CLI + library API
- [`feature-platform/feature-template/`](../feature-platform/feature-template/) — the scaffold you start from
- [`feature-platform/sample-feature/`](../feature-platform/sample-feature/) — minimal reference OSS feature (`docs-by-status`): UI + API + registration only
- [`feature-platform/sample-health-insurance-review/`](../feature-platform/sample-health-insurance-review/) — advanced reference OSS feature (`sample-health-insurance-review`): adds a config preset, a `postRuleValidation` pipeline hook, and host-GraphQL calls from the UI ([docs](extensions/sample-health-insurance-review.md))
- [`feature-platform/confbench-testset/`](../feature-platform/confbench-testset/) — reference for a **long-running background job** owned by an extension (`confbench-testset`): a Step Functions `Map` ingest that streams a 32.71 GB dataset into the host's Test Set bucket, a variant catalog shared by two function images (one source, one copy a test holds identical), and an Admin-gated feature API. Useful pattern when work is too big or too slow to sit inside a CloudFormation custom resource ([docs](extensions/confbench-testset.md))
- [`feature-platform/decision-model-decider/`](../feature-platform/decision-model-decider/) — reference for an extension whose **Lambda container image is built at publish time from an upstream Dockerfile** (`decision-model-decider`): `image/image.json` pins the upstream source and model commits for the image build's `dockerfile` recipe, and the function pulls the image by digest from the extension's ECR repository; it also ships a config preset (`config-preset/`), installed inactive with the deployed function's alias ARN filled in ([docs](extensions/decision-model-decider.md))
- Manifest schema: `lib/idp_feature_sdk/idp_feature_sdk/schemas/feature-manifest.schema.json` (or `idp-feature-cli show-schema`)
