---
paths:
  - "feature-platform/**"
---

# Feature Platform rules

Covers the Feature Platform host (`feature-platform/main-stack-extensions/`) and
the features in the repo, each an independent stack that registers with the host.
General template rules are in [infrastructure.md](infrastructure.md).

## Must
- Ship each feature as its own CloudFormation stack, deployed next to the host
  stack, that also translates to a Terraform module (`idp-feature-cli publish
  --terraform`), so it installs on a Terraform host with
  `idp-feature-cli deploy --terraform`. Use only resource types the translator
  maps, and no dynamic reference but a whole-value `{{resolve:ssm:<name>}}`.
- Use `idp-feature-cli` for the lifecycle (`init`, `validate`, `build`, `publish`,
  `deploy`). Validate `feature.yaml` against
  `lib/idp_feature_sdk/idp_feature_sdk/schemas/feature-manifest.schema.json`.
- In the UI bundle:
  - Register a UMD bundle with
    `window.IdpFeatures.register(featureId, { Component, version, displayName })`.
  - Set `version` to match `feature.yaml`.
  - Externalize React, ReactDOM, Cloudscape, aws-amplify and react-router-dom.
- Render markdown or HTML from the backend through
  `window.IdpFeatureHost.SafeMarkdown`.
- Register and unregister through the `RegisterFeature` custom resource
  (`ui-deployer/`). It invokes the host's fixed-name functions,
  `<MainStackName>-fp-register-feature` and its two siblings, falls back to their
  export on an older host, and uploads the UI bundle to the host's Web UI bucket.
- Read every host value through the pair
  `!If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/<Name>}}', { 'Fn::ImportValue': !Sub '${MainStackName}-<Name>' }]`,
  with a `HostValueSource` parameter (`exports` by default, or `ssm`) and the
  `HostValuesFromSsm` condition, so the feature installs on a Terraform host and on
  the previous host release. The names are `HOST_VALUE_NAMES` in
  `lib/idp_feature_sdk/idp_feature_sdk/host_values.py`.
- List the host values the feature reads, at deploy time and at run time, in the
  `HostValues` property of its `RegisterFeature` custom resource.
- Add a host value only by appending it to `HOST_VALUE_NAMES` and publishing it from
  the host as an `AWS::SSM::Parameter` at `/idp/<host>/<Name>`, with the same value
  and condition as its export where it has one.
- Update a host that has extensions with `idp-cli deploy --wait` (or
  `--terraform`). It names each extension reading a host value the update changes,
  from a change set or plan, refuses when one cannot be applied again, and afterwards
  applies each affected one again with the template its stack runs now. After an
  update made in the console, run `idp-cli upgrade reapply-extensions`. Treat a
  `may change` or "new value unknown until deploy" report as unresolved, never as no
  change.
- Authorize a feature API against the host's Cognito User Pool.
- Make every feature function an arm64 container image. The feature stack carries
  its own image repository, `ImageBootstrap` and `UpgradeNeutraliser`; regenerate
  the neutraliser with `python3 scripts/feature_upgrade_neutraliser.py --write`
  after adding a custom resource.
- Make every feature release install, update and uninstall against the previous
  host release as well as the current one.
- Publish with `idp-feature-cli publish`, which builds the feature's images and
  stamps their digests into the template; add `--terraform` to publish its module.
- Tag every hook Lambda `idp:feature-id=<featureId>`. In the hook:
  - Load, mutate and return the document with `idp_common.hooks`.
  - Make mutations idempotent.
  - Make whole-document changes at `postClassification` or `postRuleValidation`.
  - Register any gating `onError: fail` hook at `preprocessing`.
- On a Terraform host (`/idp/<host>/HostDeploymentTool = terraform`), install,
  update and uninstall extensions from the web UI as Terraform modules only: the
  generated configuration and the commands to run. Build it from
  `IDPClient.terraform.host_extension_*`, which reads only modules the host's
  catalog names and checks them against their `.sha256`, and renders the same root
  configuration as `idp-feature-cli deploy --terraform`.
- On a host that had the extension Terraform runner (removed in 0.7.1), keep its
  state bucket and bucket policy, `ExtensionRoleBoundaryPolicy`, the two
  `/idp/<host>/ExtensionTerraform*` values and the `idp:extension-runner` tag, and
  keep the generated configuration naming that bucket, so
  `idp-feature-cli deploy --terraform --terraform-state runner` manages what the
  runner installed.
- Bump the `version` in `feature.yaml` whenever a feature changes.
- For a paid extension, enforce entitlement in the extension's own runtime or on
  the seller side. Use `entitlementVerified` only to decide whether to warn.

## Must not
- Nest a feature inside the host template, or hardcode host ARNs or resource
  names.
- Import the host's `<MainStackName>-RegisterFeatureFunctionArn` export or its two
  siblings, or `<MainStackName>-DmnEngineFunctionArn`. An importing stack blocks
  the host's upgrade.
- Import a host export outside the host-value pair, or reference a host value's
  parameter outside it.
- Remove or rename a host value. They are append-only within a contract version.
- Uninstall and reinstall an extension to pick up a changed host value, or re-apply
  it from its version-free published template, with **Use current template**, or by
  resubmitting its template unchanged. The first deletes its data, the second may
  install a newer release, and the last two resolve nothing again: CloudFormation
  resolves a `!Sub` reference again only when its text changes, which is why the
  re-apply pins each reference to its parameter's current version.
- Register a feature anywhere except through the host's `InstalledFeatures`
  registration, or write to the host's Web UI bucket directly.
- Construct a `Document` from scratch in a hook. Doing so drops metering, errors
  and HITL state.
- Treat `uiAccessAllowed` as a licence gate.
- Bundle your own copy of React or Cloudscape.
- Publish a feature with raw `sam deploy`, `aws cloudformation deploy` or a
  custom publish wrapper.
- Hand-edit the vendored `pii-anonymizer` tree. Re-sync it through its skill.
- Call CloudFormation from a feature-platform function on a Terraform host, or
  run Terraform for an extension in the host's account (a task, a CodeBuild
  project or an image that bundles a Terraform binary).

## Verify with
- `idp-feature-cli validate ./<feature>` (which checks the host-value contract) and
  `idp-feature-cli build ./<feature>`
- `cd lib/idp_feature_sdk && python -m pytest -q`
- `scripts/tests/test_lambda_log_groups.py` and `make cfn-lint`
- `scripts/tests/test_feature_stack_host_contract.py` and
  `scripts/tests/test_image_inventory.py`
- `lib/idp_sdk/tests/unit/test_host_value_drift.py` and
  `idp-cli upgrade check --stack-name <host> --template-url <url>`
- `terraform/translator/tests/test_extension.py` and `make terraform-check`, which
  translate every feature with `--extension` and validate and mock-plan it
- `feature-platform/main-stack-extensions/tests/test_extension_terraform.py` and
  `lib/idp_sdk/tests/unit/test_extension_terraform_host.py`
- `scripts/tests/test_extension_runner_retirement.py` and
  `terraform/translator/tests/test_extension_runner_retirement.py`

## Sources
- [docs/feature-platform-developer-guide.md](../../docs/feature-platform-developer-guide.md):
  scaffolding, the host contract, entitlement, hooks, the catalog and publishing
- [docs/feature-platform-developer-guide.md#terraform-hosts---terraform](../../docs/feature-platform-developer-guide.md#terraform-hosts---terraform):
  publishing and installing a feature as a Terraform module, and what translates
- [docs/feature-platform.md#extensions-on-a-terraform-host](../../docs/feature-platform.md#extensions-on-a-terraform-host):
  the web UI on a Terraform host and the retired runner's state
- [docs/feature-platform.md](../../docs/feature-platform.md): architecture,
  deployment modes, pipeline hook semantics and config presets
- [docs/architecture.md](../../docs/architecture.md): how hooks, features and
  `idp_common` extras divide up the extension work
- [.claude/skills/sync-pii-anonymizer/SKILL.md](../skills/sync-pii-anonymizer/SKILL.md):
  re-syncing the vendored copy
