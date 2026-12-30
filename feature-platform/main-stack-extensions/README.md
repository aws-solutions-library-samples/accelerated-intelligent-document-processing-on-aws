# Phase A — Main-stack extensions

Additive pieces that the main IDP stack gains when the feature platform is turned on.
Nothing here modifies the existing main stack; this directory is self-contained and can be reviewed in isolation.

## What this adds to the main stack

| Piece | Purpose |
|-------|---------|
| `InstalledFeatures` DDB table | One row per installed feature stack. pk = `featureId`. Holds stackName, version, uiBundlePath, featureApiEndpoint, installedBy, installedAt, and the feature's Workflow API service-role registration when it has one (`workflowServicePrincipals`, `workflowServiceRolesStatus`; see [Workflow API: who the caller is](../../docs/workflows-api.md#who-the-caller-is)). |
| UI-facing resolver Lambdas | One Lambda per field for `listCatalogFeatures`, `listInstalledFeatures`, `checkFeatureEntitlement`, `getFeatureLaunchUrl`, `subscribeFeature` and `unsubscribeFeature`. On a Terraform host only (the `IsTerraformHost` condition), one more, `ExtensionTerraformFunction` (`lambdas/extension_terraform/`), serves the admin-only `getExtensionTerraformConfiguration` (the Terraform root configuration and commands that install, update or uninstall an extension, which the Admin runs) and refuses `startExtensionTerraformRun` and `getExtensionTerraformRun`, which started and read the extension Terraform runner, an ECS task removed in 0.7.1, with "The extension Terraform runner was removed in 0.7.1; run the commands shown on the extension's page." Their ARNs are plain (un-exported) stack Outputs, the `*FunctionArn` Outputs of this directory's `template.yaml` that carry no `Export`, which the main `template.yaml` forwards into the host REST dispatcher's field→function map, so the UI reaches them at `POST /op/<field>` on the host's API Gateway REST API. `ExtensionTerraformFunctionArn` is empty on a CloudFormation host, so the dispatcher routes the three Terraform fields nowhere there. The fields the dispatcher routes to this stack are the `FeaturePlatformStack.Outputs` entries the main `template.yaml` passes to the `APIRESOLVERSTACK`. |
| What the extension Terraform runner left | On a Terraform host with `EnableExtensionTerraformRunner=true` (the `IsExtensionTerraformRunner` condition), which creates no runner since 0.7.1: the runner's state bucket and its policy, `ExtensionRoleBoundaryPolicy` (when the host has no `PermissionsBoundaryArn`), the Parameter Store values `/idp/<host>/ExtensionTerraformStateBucketName` and `/idp/<host>/ExtensionTerraformPermissionsBoundaryArn` that `idp-feature-cli deploy --terraform --terraform-state runner` reads, and the runs table, which nothing reads or writes. `ExtensionTerraformFunction`'s configuration names that state bucket as its backend. |
| Install-hook resolver Lambdas | `registerFeature`/`unregisterFeature`, `registerFeatureHooks`/`unregisterFeatureHooks`, `applyFeatureConfigPreset`/`removeFeatureConfigPreset` (one Lambda per pair). These are **not** reachable through the REST dispatcher — a feature stack's own `ui-deployer` custom resource invokes them directly with `lambda:InvokeFunction`. Each has a fixed name, `<MainStackName>-fp-register-feature`, `-fp-register-feature-hooks` and `-fp-apply-feature-config-preset`, which extensions resolve when they run, and each removal ignores a `featureVersion` older than the one registered. |
| `WebUIBucket` prefix-scoped policy | Allow same-account principals with session tag `idp:feature-id=<id>` to write under `features/<id>/*`. Used by the feature-stack's UI-deployer custom resource. |
| Extra stack Exports | The three install-hook function ARNs (`<MainStackName>-RegisterFeatureFunctionArn`, `-RegisterFeatureHooksFunctionArn`, `-ApplyFeatureConfigPresetFunctionArn`), built from the fixed names so that their values cannot change again and kept for extensions written before the fixed names (this release's extensions import none of the three), plus re-exports of host resources feature stacks need: `-UserPoolId`, `-UserPoolClientId`, `-WebUIBucketName`/`-WebUIBucketArn`, `-InstalledFeaturesTableName`/`-InstalledFeaturesTableArn`, `-TrackingTableName`/`-TrackingTableArn`, `-ConfigurationTableName`/`-ConfigurationTableArn`, `-ConfigurationBucketName` (for a feature that saves configuration profiles and so must record their revisions), `-CustomerManagedEncryptionKeyArn`, and the Input/Output/Working/Discovery/Reporting/TestSet bucket and UsersTable names. |

## Files

```
main-stack-extensions/
├── template.yaml                    Self-contained nested stack (parameters reference existing main-stack resources)
├── lambdas/
│   ├── list_catalog_features/
│   ├── list_installed_features/
│   ├── check_feature_entitlement/
│   ├── extension_terraform/         Terraform host only: the extension Terraform configuration
│   ├── get_feature_launch_url/
│   ├── subscribe_feature/
│   ├── unsubscribe_feature/
│   ├── register_feature/
│   ├── register_feature_hooks/
│   └── apply_feature_config_preset/
├── conftest.py
├── tests/                           Pytest unit tests (moto-based)
├── apply-to-main-stack.md           Step-by-step instructions to wire these in
└── README.md                        (this file)
```

## Architecture

```mermaid
flowchart TD
    subgraph MainUI[Main Web UI]
        FP[FeaturePage<br/>7-state renderer]
    end

    subgraph HostApi["Host API Gateway REST API<br/>POST /op/(field), Cognito authorizer"]
        DISP[HttpApiDispatcherFunction<br/>field to function map]
    end

    subgraph MainLambdas[Feature-platform resolver Lambdas]
        L1[list_installed_features]
        L2[check_feature_entitlement]
        L3[get_feature_launch_url]
        L4[register_feature]
    end

    DDB[(InstalledFeatures<br/>DynamoDB)]
    MKT[AWS Marketplace<br/>or simulator<br/>GetEntitlements]
    SDK[idp-feature-cli<br/>publishes feature<br/>to feature bucket]

    FP --> DISP
    DISP -- listInstalledFeatures --> L1 --> DDB
    DISP -- checkFeatureEntitlement --> L2 --> MKT
    DISP -- "getFeatureLaunchUrl (admin-only)" --> L3
    L3 -. reads .-> DDB
    L3 -. reads feature bucket latest.json .-> SDK
    CR[Feature-stack<br/>RegisterFeature CR] -- "direct lambda:InvokeFunction" --> L4 --> DDB
```

The UI-facing fields travel over the host's REST API: the browser `POST`s to
`/op/<field>`, the Cognito User Pools authorizer authenticates the caller, and
the dispatcher Lambda looks the field up in its field→function map and invokes
the resolver Lambda with the resolver event shape
`{info:{fieldName}, arguments, identity}`. Install-hook fields skip the API
entirely — a feature stack's `ui-deployer` custom resource calls
`lambda:InvokeFunction` on the exported resolver ARN with that same event shape.
Each resolver enforces its own Cognito-group check, because the authorizer only
authenticates. See [`docs/migration-appsync-to-rest.md`](../../docs/migration-appsync-to-rest.md)
§5 for the full transport description.

## Hook registration is checked against the processing mode

`registerFeatureHooks` writes a feature's hooks inline into the **active** configuration
profile, and three of the seven hook points — `postOcr`, `postClassification`,
`postExtraction` — exist only on the Pipeline branch of the unified state machine.
So a registration at one of them while the active configuration sets
`use_aws_blueprints: true` produces a hook that is never invoked.

With `onError: fail` that registration is **refused** (a `ValueError`, which fails
the feature stack's install): the policy declares a gate, and a hook that cannot
run cannot gate. Any other policy is advisory, so it registers and the response
carries a `warnings` entry, which the calling custom resource logs. A hook
registered `enabled: false` is skipped by the dispatcher in every mode, so it is
not a gate anywhere and not refused. The point-mode table comes from
`lambdas/register_feature_hooks/hook_point_reachability.py`, generated from the
state machine definition by `scripts/generate_hook_point_reachability.py`.

`applyFeatureConfigPreset` applies the same rule, because a feature can ship its
hook **inside its config preset** rather than calling `registerFeatureHooks` — and
both bundled extensions do exactly that, so the hook travels with the classes it
belongs to and activating the profile brings both. It judges the preset merged over
the host default, and the preset is the delta: a preset that says nothing about
hooks is unaffected by a hook already stored in `Config#default`. The shared
implementation is `idp_common.config.hook_reachability.reject_inert_gating_hooks`,
which the `updateConfiguration` mutation uses too.

Registration time cannot be the whole check, because `use_aws_blueprints` can change after a
hook is registered — the dispatcher repeats the audit on every document and
records it at `$.HookResults.preprocessing.Payload.unreachableHooks`. Both halves
are described in
[`docs/feature-platform.md`](../../docs/feature-platform.md#not-every-hook-point-exists-in-every-processing-mode).

## When a registered hook fires

Registering a hook says at which point it is invoked, not on which runs. A run does
the steps its run plan names and fires the hooks of those steps only: the run after
a completed review starts at the step that applies the review and passes
`postRuleValidation`, `postSummarization` and `postprocessing`; a reprocess from a
later step passes the points from that step on; a rejected review fires nothing.
A document held in a review queue stops after `postRuleValidation`, so that point is
passed before the review and again after it.

A run after a completed review that has to extract sections again (in Pipeline
mode, when the reviewer changed the pages of a section or a section has no result)
starts at extraction instead. It passes `postExtraction` for each section it
extracts, then applies the review, then passes `postRuleValidation`,
`postSummarization` and `postprocessing`. Every hook in that run receives `runKind`
`review_completed`, `startStep` `extraction` and `reviewed` false, because the newly
extracted values are not reviewer-confirmed.

The dispatcher tells the hook which run it is in with three event fields, `runKind`,
`startStep` and `reviewed`. The contract is in
[`docs/feature-platform.md`](../../docs/feature-platform.md#when-hooks-fire), and the
helper-side description in the
[hooks README](../../lib/idp_common_pkg/idp_common/hooks/README.md#when-a-hook-fires-and-which-run-it-is-in).


## Why additive + flag-gated?

The main `template.yaml` declares an `EnableFeaturePlatform` parameter (default `'true'`), and everything in this directory is deployed (or not) by a single nested-stack `AWS::CloudFormation::Stack` resource — `FeaturePlatformStack` — guarded by the `IsFeaturePlatformEnabled` condition. The feature platform's GraphQL types live in the schema of record, `nested/api-resolvers/src/api/schema.graphql`, wrapped in clearly-marked `# === Feature Platform (optional) ===` block comments so they can be lifted back out if needed; its Query and Mutation fields are inlined into the main `type Query` and `type Mutation` declarations, under the `Feature Platform (optional) — queries` and `— mutations` markers. This directory holds no copy of them, so that file is the only place to change. That schema file is no longer served by AppSync — AppSync was removed — but it remains the authoritative baseline for field-level RBAC (`scripts/sdlc/scan_api_rbac.py`) and for the dispatcher's argument validation spec (`scripts/sdlc/generate_api_validation_spec.py`), so a new feature field still has to be declared there.

See [`apply-to-main-stack.md`](apply-to-main-stack.md) for exact integration steps.
