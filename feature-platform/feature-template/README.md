# Feature Template — copy this to start a new feature

This is a scaffold for building an installable IDP Accelerator subscription
feature. The recommended way to use it is via the SDK CLI:

```bash
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_feature_sdk
idp-feature-cli init ./my-feature \
    --feature-id my-feature \
    --display-name "My Feature"
```

That copies this directory and substitutes the placeholder `featureId` /
`displayName` / `version` literals throughout. You can also `cp -r` the
whole directory and find-replace `my-feature` / `My Feature` / `0.1.0`
manually if you prefer.

## Structure

```
feature-template/
├── feature.yaml              # Manifest — edit featureId, displayName, etc.
├── template.yaml             # CloudFormation stack for the feature
├── feature-api/              # Optional backend Lambda(s) + HTTP API Gateway
│   ├── handler.py
│   └── tests/
│       └── test_handler.py   # Pytest stub — `cd feature-api && pytest`
├── feature-ui/               # React UMD bundle — rendered inside the host UI
│   ├── package.json
│   ├── vite.config.ts
│   ├── tsconfig.json
│   ├── src/
│   │   ├── entry.tsx         # Calls window.IdpFeatures.register(...)
│   │   └── App.tsx           # Your feature's root React component
│   └── index.html            # Needed by Vite dev server; not published
├── ui-deployer/              # Custom-resource Lambda that copies the UMD
│                             # bundle from the feature bucket into the main
│                             # stack's WebUIBucket. Registers the feature by
│                             # invoking the host's registerFeature resolver
│                             # Lambda directly on stack Create/Delete.
│   └── handler.py
└── publish.py                # Thin wrapper that calls idp-feature-cli publish
```

## Workflow

```mermaid
sequenceDiagram
    participant Dev as Developer
    participant CLI as idp-feature-cli
    participant S3 as Feature Bucket
    participant Admin as IDP Admin
    participant Main as Main Stack

    Dev->>CLI: idp-feature-cli publish .
    CLI->>CLI: validate feature.yaml
    CLI->>CLI: npm run build (UMD bundle)
    CLI->>CLI: static-validate bundle
    CLI->>S3: upload template.yaml, ui-bundle.js, manifest.json
    CLI->>S3: update latest.json
    CLI-->>Dev: print Launch Stack URL

    Admin->>Main: opens "Extensions" → My Feature
    Main-->>Admin: shows InstallPrompt (admin + ACTIVE)
    Admin->>Main: clicks Launch Stack → opens CFN Console
    Admin->>Main: Create Stack
    Main->>Main: deploys feature stack
    Main->>Main: ui-deployer CR copies bundle to WebUIBucket
    Main->>Main: register-feature CR puts row in InstalledFeatures DDB
    Admin->>Main: reloads page — feature UI is now live
```

## Implementing the host contract

### UI bundle
Your `feature-ui/src/entry.tsx` **must** call:

```ts
// __FEATURE_ID__, __FEATURE_VERSION__ and __FEATURE_DISPLAY_NAME__ are injected by
// vite.config.ts from feature.yaml at build time; do not hand-edit them.
window.IdpFeatures.register(__FEATURE_ID__, {
  Component: App,              // receives FeatureContext as props
  version: __FEATURE_VERSION__,
  displayName: __FEATURE_DISPLAY_NAME__,
});
```

And your `feature-ui/vite.config.ts` **must** externalise React/ReactDOM/
Cloudscape/aws-amplify (see the provided example).

The host passes the `FeatureContext` fields to `App` as props, including
`locale`, the web UI's language (see
[Follow the web UI's language](../../docs/feature-platform-developer-guide.md#optional-follow-the-web-uis-language)),
`setToolsContent` and `openTools` for the host's help panel (see
[Supply the help panel](../../docs/feature-platform-developer-guide.md#optional-supply-the-help-panel)),
and `subPath` and `navigate` for bookmarkable URLs inside your extension (see
[Deep-linkable sub-paths](../../docs/feature-platform-developer-guide.md#optional-deep-linkable-sub-paths)).
The registration may also carry `nav`, entries for the host's side navigation (see
[Side-navigation entries](../../docs/feature-platform-developer-guide.md#optional-side-navigation-entries)).

### Backend API (optional)
If your feature needs a backend, `template.yaml` should create an HTTP API
Gateway + Lambda(s) and output the endpoint. The ui-deployer CR reads that
output and writes it to `InstalledFeatures.featureApiEndpoint` so the
host passes it to your UI via `FeatureContext.featureApiEndpoint`.

Cognito JWT auth: the UI calls `context.getAuthToken()` to get a fresh
Bearer token — configure your API Gateway to verify against the main stack's
User Pool (import `<MainStackName>-UserPoolId`).

### Main-stack registration
Your `template.yaml` must include a `RegisterFeature` custom resource
(see `ui-deployer/handler.py`) that invokes the host's `registerFeature`
resolver Lambda on Create/Update, and its `unregisterFeature` field on a Delete only
when the stack is deleted (or the Terraform bridge destroys it) or a later update
removes the resource. A rename keeps the registration, and an update's rollback
keeps the version it returns to registered (the contract in
[`idp_common/cfn/README.md`](../../lib/idp_common_pkg/idp_common/cfn/README.md)).
Without this, your feature never shows up in the UI's nav.

The call is a plain `lambda:Invoke` of the host's `registerFeature` function, with
the payload
`{"info": {"fieldName": "registerFeature"}, "arguments": {...}, "identity": {...}}`.
The handler finds the function when it runs, with `idp_common.cfn.host_functions`:
the fixed name `<MainStackName>-fp-register-feature` on a host of this release, or
on an older host the ARN of its `<MainStackName>-RegisterFeatureFunctionArn` export,
read with `ListExports`. Do not import that export: its value changes with the host's
upgrade to this release, and an importing stack blocks that upgrade. The role needs
`lambda:InvokeFunction` on the fixed name of each host function the deployer calls
(only `register-feature` here), and on `function:<MainStackName>-*` only for those
functions' logical-id tag (an older host's generated names), a `Deny` on
functions tagged `idp:api-resolver=true`, and `cloudformation:ListExports`, as this
template's `template.yaml` grants them. (This replaced a SigV4-signed AppSync mutation; AppSync
has been removed from the solution, but the resolver event shape is unchanged, which
is why the payload still looks like a GraphQL resolver event.)

Every function is a container image, built when the extension is published, and the
stack copies its own images into its own repository: keep `ImageRepository`,
`ImageBootstrapRole`, `ImageBootstrapLogGroup`, `ImageBootstrapFunction` and
`ImageBootstrap`, and give every new function `DependsOn: ImageBootstrap`.

## Add to the catalog & publish

Adding the feature to the catalog is what makes it discoverable in the UI:

- **OSS** — add `{ path: feature-platform/<your-feature> }` to
  `config_library/extensions-oss.yaml`, then `idp-cli publish`.
- **Marketplace** — publish to your private seller bucket and add an entry to
  `config_library/extensions-marketplace.yaml`.

In the default **auto-subscribe** mode, OSS features skip the subscribe step and
go straight to **Install**.

See the full walkthrough — host contract, catalog registration for both kinds,
and local end-to-end testing — in the
[Feature Platform Developer Guide](../../docs/feature-platform-developer-guide.md).
