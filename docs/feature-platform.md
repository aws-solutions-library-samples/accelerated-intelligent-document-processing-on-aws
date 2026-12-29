---
title: "Feature Platform"
description: "The framework for installable extensions (preview): catalog, installation and runtime behavior"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Feature Platform

> **Status: preview.** The Feature Platform is the *framework* for installable
> extensions; it is still being built out. Today it ships with a single bundled
> demo extension so you can see the mechanism end-to-end — more open-source
> extensions will follow. **AWS Marketplace–delivered (paid) extensions are a
> future capability: the framework supports them, but none exist yet.**
>
> The platform is **on by default** (`EnableFeaturePlatform=true`) in
> **auto-subscribe** mode — every catalog extension is installable directly,
> with no entitlement checks (the only mode exercised today). The
> Marketplace/entitlement path (`FeaturePlatformSimulatorEndpoint`,
> Subscribe → Active flow) is wired but unused until paid extensions ship. Set
> `EnableFeaturePlatform=false` to remove the platform entirely.
>
> `EnableFeaturePlatform` can be flipped in either direction on a live stack, so a
> stack created with the platform off can adopt it later
> ([#845](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/845)).
> Coming from 0.6.9 or earlier, enabling it takes **two separate stack updates** —
> see [Enabling the platform on an existing stack](#enabling-the-platform-on-an-existing-stack).
> Turning it **off** deletes the platform resources, so uninstall any extension
> stacks first — see [Turning the platform off](#turning-the-platform-off).

The Feature Platform turns the IDP Accelerator main stack into a **host** for
*installable extensions* — add-ons that are discovered and installed at runtime
without rebuilding the host. It is designed to grow into a catalog of
extensions over time.

A "feature" is an independent CloudFormation stack that an admin launches into
the **same AWS account** as the main IDP stack. Once the feature stack creates,
a custom resource uploads the feature's UI bundle into the main stack's
`WebUIBucket` and registers itself in the `InstalledFeatures` DynamoDB table.
From that moment on the feature appears as a new nav item inside the existing
IDP web UI, with its own page backed by a UMD-loaded React bundle.

## Deployment modes

Two **independent** parameters: `FeaturePlatformSubscriptionMode` chooses *which*
API answers "is this account subscribed?", and
`FeaturePlatformSimulatorEndpoint` chooses *where* that call goes. They used to
be coupled — the mode was inferred from whether an endpoint was set — which made
the production path unreachable whenever a simulator was configured, so it could
never be exercised in development.

| `FeaturePlatformSubscriptionMode` | API called | Notes |
|---|---|---|
| `marketplace-live` *(default)* | **Buyer-side** `marketplace-agreement:SearchAgreements` | The production path. See [Subscription checks](#subscription-checks-for-paid-extensions). |
| `marketplace` | **Seller-side** `marketplace-entitlement:GetEntitlements` | Only meaningful against a simulator — the real API returns an empty list from a buyer account. |
| `auto` | none | Every catalog extension is treated as subscribed; the UI goes straight to Install. |

`EnableFeaturePlatform=false` removes the platform entirely (no resources
created), regardless of the above.

| `FeaturePlatformSimulatorEndpoint` | Effect |
|---|---|
| `''` *(default)* | Calls go to real AWS Marketplace. |
| `https://…` | Base URL of a marketplace-simulator. Used for the buyer-console redirect **and** as the endpoint override for the emulated AWS APIs (`AWS_ENDPOINT_URL_MARKETPLACE_AGREEMENT` / `…_MARKETPLACE_ENTITLEMENT_SERVICE`), so a simulator can back either mode. |

### A simulator with an IAM-authorized control endpoint

A simulator can serve its control routes (`/admin/*` and `/buyer/*`) only through
a separate **control endpoint**: a Lambda function URL with `AuthType: AWS_IAM`.
Its public endpoint then answers those routes with HTTP 403 and
`{"__type": "ControlPlaneNotServedHere"}`. Two optional parameters, next to
`FeaturePlatformSimulatorEndpoint`, point the host at it:

| Parameter | Terraform variable | Value |
|---|---|---|
| `FeaturePlatformSimulatorControlEndpoint` | `feature_platform_simulator_control_endpoint` | The control endpoint's function URL, `https://<url-id>.lambda-url.<region>.on.aws/`. Nothing else is accepted. |
| `FeaturePlatformSimulatorControlFunctionArn` | `feature_platform_simulator_control_function_arn` | The ARN of the function behind that URL, with its alias qualifier when the URL is on an alias. Required with the endpoint, and refused without it. |

When both are set, the **Unsubscribe** call (`/admin/entitlements/expire`) goes to
the control endpoint with a SigV4 signature for service `lambda`, made with the
Feature Platform resolver role. That role is then granted `lambda:InvokeFunctionUrl`
and `lambda:InvokeFunction` on that one function ARN and nothing else; with the
parameters empty it holds no Lambda invoke permission at all. Both actions are
what the [Lambda Developer Guide](https://docs.aws.amazon.com/lambda/latest/dg/urls-auth.html)
requires for a function URL with `AuthType: AWS_IAM`, and `lambda:InvokeFunction`
also lets the role invoke that one function directly; a simulator that wants
function URL calls only can require `lambda:InvokedViaFunctionUrl` in its resource
policy. For a function in another account, that account must also allow the role
in the function's resource policy. The host publishes the endpoint as
`/idp/<MainStackName>/FeaturePlatformSimulatorControlEndpoint` (host contract
revision 5), and `idp-feature-cli` signs its own simulator calls for it (see
[Seeding a simulator with an IAM-authorized control endpoint](feature-platform-developer-guide.md#seeding-a-simulator-with-an-iam-authorized-control-endpoint)).

With both parameters empty, the default, every call goes to
`FeaturePlatformSimulatorEndpoint` unsigned, as before. The resolver role is shared
by the Feature Platform's API resolver functions, so each of them holds the grant
while it is configured, although only Unsubscribe uses it.

The marketplace simulator is **not** bundled with the open-source distribution.
It is shipped separately and can be bolted onto a running stack with no rebuild.
See [Simulator fidelity contract](feature-platform-developer-guide.md#simulator-fidelity-contract)
for what a faithful simulator has to implement — in particular, a simulator that
makes `GetEntitlements` *succeed* for a buyer-side caller reproduces the opposite
of real behavior and will validate a design that fails silently in production.

## Two kinds of extensions

| | **OSS extension** | **Marketplace extension** |
|---|---|---|
| `source` | `oss` | `marketplace` |
| Example | `docs-by-status`, `sample-health-insurance-review` (the bundled samples) | `idp-auto-optimizer` (Auto Optimizer) |
| Where the template lives | the artifacts bucket, under a version-free `<prefix>/extensions/<id>/` base | a **per-Region seller bucket**, under a version-free base — see [Region availability](#region-availability) |
| Region-scoped? | no — published with the host | **yes** — one published copy per supported Region |
| Subscribe step | none — installable directly | UI links to the AWS Marketplace listing; buyer subscribes there |
| How `getFeatureLaunchUrl` produces the template URL | bare public S3 HTTPS URL | bare public S3 HTTPS URL for the **Region's** bucket, looked up in the catalog's `regions` map (no presign) |
| Install gate | none | advisory entitlement check on the Launch button; the real gate is the subscription + the extension's runtime check |

## Catalog & discovery

Discovery is **manifest-driven** — the host never lists buckets (the artifacts
and seller buckets permit `GetObject` only, not `ListObjectsV2`).

- A single **`catalog.json`** lists every feature, OSS and marketplace, with
  the metadata the UI needs (displayName, version, `source`, and — for
  marketplace features — `productCode` + `marketplaceListingUrl`). From catalog
  schema 1.2 an entry can also carry `translations`, the name and description in
  other languages, which the UI shows when it is in that language
  ([Translating the catalog name and description](feature-platform-developer-guide.md#translating-the-catalog-name-and-description)).
- `catalog.json` is produced by **`idp-cli publish`**, which merges the
  open-source features it bundles with the curated closed-source list in
  **`config_library/extensions-marketplace.yaml`** (the single checked-in source
  of truth for marketplace extensions).
- At **deploy time** the main stack's `ConfigurationCopyFunction` copies
  `catalog.json` (with the rest of `config_library/`) into the stack's own
  **ConfigurationBucket**. At **runtime** `listCatalogFeatures` reads it from
  ConfigurationBucket with one `GetObject` — so the **deployed stack does not
  depend on the artifacts bucket** for the catalog.
- To add a marketplace extension: add an entry to
  `config_library/extensions-marketplace.yaml`, re-publish, and run a stack update
  (the catalog is refreshed into ConfigurationBucket on create/update). The
  feature then appears in the "Extensions" nav with a Subscribe CTA (unless
  its entry sets `showInNav: false`, in which case it's discoverable under
  **Extensions → Browse catalog** only until installed — the bundled reference
  samples do this).

![Extensions catalog listing installed extensions and the two reference samples available to install](../images/feature-platform-extensions-catalog.png)

### Region availability

Marketplace extensions are **Region-scoped**. The publish bakes Region-specific
S3 locations into the published template: the artifacts bucket and image list the
extension stack's `ImageBootstrap` copies its images from, and, for a function
packaged as a zip, the absolute `s3://bucket/key` `CodeUri` that `sam package`
writes, which must live in the function's own Region — so each supported Region
needs its own published copy. `idp-cli publish` writes the image locations for the bundled extensions it builds, and `idp-feature-cli publish` writes them for any other extension, after building its images (see [Extensions whose functions are container images](feature-platform-developer-guide.md#extensions-whose-functions-are-container-images)). Catalog schema **1.1** therefore maps each
Region to an *explicit* bucket + template key:

```yaml
regions:
  us-west-2:    { sellerBucket: aws-ml-blog-us-west-2,    templateKey: artifacts/genai-idp-mp/extensions/idp-auto-optimizer/template.yaml }
  us-east-1:    { sellerBucket: aws-ml-blog-us-east-1,    templateKey: … }
  eu-central-1: { sellerBucket: aws-ml-blog-eu-central-1, templateKey: … }
  ca-central-1: { sellerBucket: aws-bigdata-blog-replica-ca-central-1, templateKey: … }
```

Note the `ca-central-1` bucket: the basename is **not** uniform across Regions.
Three Regions publish to `aws-ml-blog-<region>`, Canada to
`aws-bigdata-blog-replica-ca-central-1`. `aws-ml-blog-ca-central-1` is a real
bucket with nothing published to it, so a name built from one basename plus a
Region list resolves successfully and serves nothing there.

`getFeatureLaunchUrl` **looks the caller's Region up** in that map and fails
closed ("not available in `<region>`") when it's absent, and
`listCatalogFeatures` reports `availableInRegion` / `availableRegions` so the UI
shows that up front instead of a Subscribe button that dead-ends.

> **The host never derives a bucket name** by concatenating a basename with the
> Region. S3 bucket names are global and guessable, so a derived name in a Region
> we don't publish to could resolve to a bucket somebody else owns — and the
> customer would be handed a CloudFormation template we did not write. This is a
> security property, not tidiness.

`templateKey` is **version-free** and must stay that way: a version-bearing key
goes stale the moment a customer runs a stack Update. Versioned artifacts live
under `<base>/<version>/` and the feature stack self-locates them from the
`FEATURE_VERSION` baked into its template at publish time.

Marketplace artifacts are **public-read**, which is forced rather than chosen:
the registered Quick Launch template URL is fetched by AWS Seller Ops during
listing review and by CloudFormation in an arbitrary buyer account, and the
image blobs and manifests the extension stack's `ImageBootstrap` copies (and any
Lambda code zips) are read from the buyer's account at deploy time. There is
therefore **no presign** — it could only ever have covered the template, while
its expiry broke long-running CFN "Update stack" sessions. The commercial gate is
the Marketplace subscription plus the extension's own runtime entitlement check;
the host's entitlement check on the Launch button is an **advisory UX gate**.

### Subscription checks for paid extensions

Set by `FeaturePlatformSubscriptionMode` (only consulted when no simulator
endpoint is configured):

| Mode | What it does |
|---|---|
| `marketplace-live` *(default)* | Queries the **buyer-side** AWS Marketplace Agreement API (`SearchAgreements`) for an ACTIVE `PurchaseAgreement` on the extension's `productId`. |
| `auto` | Skips the check; every catalog extension is treated as subscribed. |

**Why not `GetEntitlements`?** It's the obvious API and it does not work here —
in the most misleading way possible. Called from a buyer account it returns HTTP
200 with an *empty* list rather than an error, for two independent reasons:

1. It's a **seller-side** API. AWS's SaaS guidance is that these calls "must be
   signed by credentials from your AWS Marketplace Seller account".
2. Entitlement records only exist for SaaS **Contract** products. A usage-based
   SaaS *Subscription* meters instead and has no entitlements at all. Verified
   against the live listing **from the seller account** with the correct product
   code — it still returns an empty list, so this is a property of the pricing
   model, not a permissions problem.

A fail-closed gate on that would deny every legitimate customer while logging
nothing — and would look perfectly healthy in CI against the simulator. AWS
License Manager (`ListReceivedLicenses`) was also ruled out: it fails with
`AccessDeniedException: Service role not found` until a service role is created
in the buyer account, which we can't require of a customer.

Verified against the live listing across **every** caller/subscription combination:

| Caller | Subscribed to this product? | `GetEntitlements` | `SearchAgreements` |
|---|---|---|---|
| Buyer account | no | `[]` | `[]` (correct negative) |
| Buyer account | **yes** | **`[]`** | **ACTIVE agreement** (correct positive) |
| **Seller** account | n/a (product owner) | **`[]`** | ACTIVE agreement via `PartyType=Proposer` |

`GetEntitlements` returns an empty list in **every** case — including from the
seller account, and including for a genuinely subscribed buyer. There is no
configuration in which it answers this question for a usage-based SaaS listing,
because such a listing has no entitlement records at all. `SearchAgreements`
answers correctly in every case.


The three outcomes are deliberately distinct:

| Outcome | State | Meaning |
|---|---|---|
| ACTIVE agreement found | `ACTIVE` (`source: marketplace-live`) | Subscribed. |
| Call succeeded, nothing matched | `NONE` (`source: marketplace-live`) | Authoritative — `SearchAgreements` is scoped to the caller's own account. UI shows Subscribe. |
| Call **errored** | `ACTIVE` (`source: advisory`) | Indistinguishable from "not subscribed", so we allow and log loudly. |

That last row is the important one: failing closed on a permissions gap or an
unsupported partition would lock a paying customer out of an extension they
bought. Each paid extension performs its own runtime entitlement check, so a
permissive host gate costs nothing while a restrictive one is a support incident.
For the same reason, the host's check on the Launch button is **advisory**.

> **Known false-negative.** If an AWS Organization holds the subscription in the
> management account while the IDP stack runs in a member account,
> `SearchAgreements` from the member account reports nothing. `NONE` therefore
> routes to Subscribe rather than hard-blocking.

To reproduce any of this against a live account:

```bash
scripts/marketplace/verify_entitlement.sh          # Auto Optimizer defaults
scripts/marketplace/verify_entitlement.sh <productCode> <productId> [listingId]
```

It runs both APIs side by side with a positive control, so an empty result is
distinguishable from a broken one.

### The authority is per extension, not per stack

Each extension declares a **`licenseMode`** naming the authority that must confirm
its subscription — `none`, `simulated`, or `marketplace-live` — and one stack
resolves different extensions against different authorities:

| Mode | Who answers | Reported source |
|---|---|---|
| `marketplace-live` | buyer-side `SearchAgreements` against **real AWS** | `marketplace-live` (verified) |
| `simulated` | seller-side `GetEntitlements` against the stack's marketplace-simulator | `simulated` |
| `none` | nobody | `oss` for an OSS extension, `auto` for a paid one |

That is what lets one stack host a **listed, published** extension confirmed
against real AWS Marketplace *alongside* **in-development** extensions checked
against a simulator, and OSS extensions checked against nothing. Choosing the
authority once for the whole stack made that impossible: pointing the stack at a
simulator pointed it there for everything, including a live listed product — so
the host showed a simulator-backed "Subscription active" for an extension that
only honours real Marketplace, and the extension correctly disagreed.

It is declared in two places, deliberately:

| Where | Governs |
|---|---|
| `config_library/extensions-marketplace.yaml` | the **host's** check for that extension |
| the extension's own `template.yaml` (from its `feature.yaml` manifest) | the **extension's** own check |

The extension's value is propagated to the host through `registerFeature` at
install and stored on the `InstalledFeatures` row, which is what makes the
catalog entry verifiable rather than aspirational: the host prefers it, so its
check lands on the authority the extension actually honours, and it reports a
mismatch when the two disagree.

**Resolution order** for a feature's host-side authority:

1. `licenseMode` on the `InstalledFeatures` row (propagated at install), else
2. `licenseMode` in the catalog entry, else
3. the legacy stack-wide `FeaturePlatformSubscriptionMode`, else
4. `marketplace-live` for a marketplace catalog entry / `none` for OSS.

Steps 2–3 are what keep an existing stack working: current catalogs always carry
an explicit value (publish.py bakes one), so step 3 is reached only by a
catalog.json published before the field existed.

**The two defaults are deliberately opposite.** Missing on the *host* side means
`marketplace-live`; missing on the *extension* side means `none`. The failure
directions differ: an extension must never lock a paying customer out of something
they bought, so it degrades to serve-and-declare; a host must never *over-claim*
verification for something in the marketplace catalog, so it degrades to the
strictest authority. Please keep both.

`licenseMode` is **not** inferred from `marketplaceListingUrl`. That would break
the simulator dev loop for paid extensions — the case this design exists to
support, since a listed product still has to be developed against a simulator
before release — and listing-URL presence tracks "somebody filled in the entry
template", not "this listing is live".

**What stays stack-scoped:** where the simulator *lives*
(`FeaturePlatformSimulatorEndpoint`), and a kill switch
(`FeaturePlatformSubscriptionMode=auto`, "check nothing on this stack"). Location
is a property of the deployment; authority is a property of the extension.

**When the two disagree,** the host warns rather than enforcing on the extension's
behalf: it stops *claiming* an authority the extension does not use — no green
"Subscription active" sourced from a simulator for that extension, and no
simulator Subscribe button for it — but it does not add a second gate. Two
independent gates that can disagree is the original problem in mirror image, and
the extension's own gate is already the answer.

> **Anything simulator-backed counts as UNVERIFIED — including a
> `marketplace-live` extension whose call was redirected.** A feature's
> `licenseMode` chooses *which API* the host calls;
> `FeaturePlatformSimulatorEndpoint` says *where a simulated call goes*. Only the
> endpoint the call actually used decides what the host may claim: an answer from
> anything other than real AWS is reported as `entitlementSource: simulated`. That reports `entitlementVerified: false`, raises the "Access allowed
> without a verified subscription" banner, and fires the
> `UnverifiedEntitlementGrant` metric — the same treatment as `auto` and
> `advisory`. Only a `marketplace-live` check against **real AWS** counts as
> checked. Expect the banner in development; if you see it in production, the
> stack is pointed at a simulator.
>
> Deriving this from the endpoint rather than from a parameter is deliberate:
> previously the source was the `FeaturePlatformSubscriptionMode` parameter, so
> `marketplace-live` plus a simulator endpoint reported simulator answers as a
> *verified live Marketplace check* — silently fooling any extension following the
> documented advice to trust `entitlementVerified`. The live authority is now
> pinned to real AWS by construction, and the reported source is anchored to the
> endpoint each individual call used, so the invariant survives a stack that
> resolves different extensions against different authorities.
>
> **Developing against the simulator.** The bundled marketplace-simulator
> implements a subset of the Agreement API: it rejects the buyer-side `PartyType`
> filter, and it records agreements under the product **code** rather than the
> product entity id (its buyer console is keyed on `productCode`). The resolver
> accommodates both — but only when an endpoint override is in effect, since real
> AWS accepts `PartyType` and rejects the reduced filter set outright. The
> production query is therefore never weakened, and nothing found via those
> retries can be reported as verified.

### "Update available" badges

The badge compares the version in the `InstalledFeatures` table against the
extension's **live** `latestVersion`, resolved in this order:

1. **`<base>/latest.json`, read at runtime.** The extension publisher rewrites
   this object on every release (`{featureId, version, displayName,
   bundleSha256, publishedAt}`), so a new extension version reaches customers
   **without re-releasing the accelerator and without a stack update**. This
   applies to OSS and marketplace extensions alike.
2. **The catalog's `latestVersion`** — the fallback, used when `latest.json`
   isn't reachable.

The runtime read is designed to be invisible when it fails, because it runs on
every page load:

- **Fail soft** — unreachable object, bad JSON, blocked egress, or an
  unpublished Region all fall back to the catalog value and ultimately to no
  badge. It never surfaces an error.
- **Cached** — memoized per (bucket, key) for `LATEST_JSON_TTL_SECONDS`
  (default 300s); failures are cached for a shorter negative TTL so a missing
  object doesn't cost a round trip every time. Set `LATEST_JSON_LOOKUP=false` to
  disable the lookup and use the catalog only.
- **Anonymous first** — the GET is unsigned, since a `--public` publish grants
  anonymous read on the extension's prefix through the bucket policy. The host
  needs no IAM grant and no permission of its own for it, so enabling it cannot
  regress an existing deployment. If public read is refused the host retries *signed*, which lets an
  OSS extension self-published to a private bucket still get badges — list that
  bucket's object ARN in `SellerBucketObjectArns` to allow it.

Comparison is proper SemVer, and a badge appears only when the published version
is strictly **newer**. A feature installed with `idp-feature-cli deploy
--from-code` can legitimately be *ahead* of what's published; treating "differs"
as "update available" would invite a downgrade.

Consequently `latestVersion` in `config_library/extensions-marketplace.yaml` is
only a seed/fallback. Keeping it roughly current is still useful — it's what a
stack sees when `latest.json` is unreachable — but shipping an extension release
no longer requires touching this repo.

The separate Build Info **"update available"** indicator for the *accelerator
itself* works differently: `idp-cli publish` writes a small pointer object,
`<prefix>/idp-main-latest.json` (`{version, templateUrl}`), to the public
artifacts bucket on every release, and the `getLatestPublishedVersion` resolver
reads that one known key with a single `GetObject` (no `ListObjectsV2`, so it
works against the public release bucket). The check is disabled when
`PUBLIC_ARTIFACTS_BUCKET` is unset.

### Badges in the side navigation

The **Extensions** section of the side navigation puts a badge beside an
extension that needs an action, and names the action only where the
extension's page offers it. The page and the navigation take that decision from
the same functions (`src/ui/src/components/feature-page/install-offer.ts`), so a
badge cannot invite an action its page does not offer. The navigation has no
per-extension subscription verdict: the page asks for one, and the navigation
does not, because that check can call AWS Marketplace and the navigation is drawn
on every page. So it treats an open-source extension as entitled, which it
always is, and an AWS Marketplace extension as not known to be entitled.

For an extension that is not installed:

- **Not in this Region** when the catalog says the extension is not published
  for the deployment's Region. This comes first, because a subscription could
  not be used here.
- **Install**, for an Admin, only where the page offers the install button: an
  open-source extension, on a host that can install the release. On a
  Terraform host, a release that publishes no Terraform module does not count.
- **Not installed** in every other case: a user who is not an Admin, an AWS
  Marketplace extension, whose page shows the subscription state first, or a
  release the host cannot install. For a Marketplace extension the hover text
  adds that it requires an AWS Marketplace subscription.

For an installed extension whose published version is newer (see
["Update available" badges](#update-available-badges) above):

- **Update**, for an Admin, only where the page offers the update button: the
  subscription is active and the host can install the newer release, which from
  the navigation means an open-source extension.
- **Update available** in every other case: a user who is not an Admin, an AWS
  Marketplace extension, or a release a Terraform host cannot install.

An installed extension that is up to date has no badge.

## Architecture

```mermaid
flowchart LR
    subgraph MainStack [Main IDP Accelerator Stack]
        UI[Web UI<br/>nav + FeaturePage]
        RestApi[API Gateway REST API<br/>POST /op/&lt;field&gt;]
        Dispatcher[Dispatcher Lambda<br/>HttpApiDispatcherFunction]
        UiResolvers[feature-platform<br/>UI-facing resolver Lambdas]
        InstallResolvers[feature-platform<br/>install-hook resolver Lambdas]
        InstalledDDB[(InstalledFeatures<br/>DDB table)]
        WebBucket[(WebUIBucket<br/>features/&lt;id&gt;/v&lt;ver&gt;/)]
        ConfigBucket[(ConfigurationBucket<br/>catalog.json)]
    end

    subgraph FeatureStack [Feature Stack<br/>e.g. 'docs-by-status']
        FCR[Custom Resource<br/>uploads UI + registers]
        FAPI[HTTP API<br/>+ Lambda]
        FData[DDB / S3]
    end

    subgraph Marketplace [AWS Marketplace<br/>or simulator (optional)]
        ENT[Entitlements]
    end

    UI -- listCatalogFeatures --> RestApi
    UI -- listInstalledFeatures --> RestApi
    UI -- checkFeatureEntitlement --> RestApi
    UI -- getFeatureLaunchUrl --> RestApi
    UI -- subscribeFeature --> RestApi
    UI -- unsubscribeFeature --> RestApi
    RestApi -- Cognito authorizer --> Dispatcher
    Dispatcher -- invoke by field --> UiResolvers
    UiResolvers --> InstalledDDB
    UiResolvers -- GetObject catalog.json --> ConfigBucket
    UiResolvers -. only when endpoint set .-> ENT
    FCR -- direct Lambda invoke --> InstallResolvers
    InstallResolvers --> InstalledDDB
    FCR --> WebBucket
    UI -- dynamic UMD load --> WebBucket
    UI -- feature REST calls --> FAPI
```

### Moving pieces

| Component | Lives in | Purpose |
|-----------|----------|---------|
| `FeaturePlatformStack` | nested stack from `feature-platform/main-stack-extensions/template.yaml` | Owns the `InstalledFeatures` DynamoDB table and the feature-platform resolver Lambdas. The six UI-facing fields are reached through the REST API dispatcher (`HttpApiDispatcherFunction` in `nested/api-resolvers/`), which the stack feeds by exporting each resolver's ARN; the six install-time fields are invoked directly by feature stacks via `lambda:InvokeFunction` on those same exported ARNs. |
| Feature catalog | `catalog.json` in the host's **ConfigurationBucket** | Lists the published features. The main stack copies it there at deploy time, and `listCatalogFeatures` / `getFeatureLaunchUrl` each read it with a single `GetObject` — no bucket listing. The key is the `CatalogKey` parameter on the feature-platform stack, defaulting to `config_library/catalog.json`; pointing `ConfigurationBucketName` at nothing disables catalog-driven discovery. |
| `FeatureBucket` | a **parameter on each feature's own stack**, not a resource in the main `template.yaml` | The bucket a launched feature stack reads its own artifacts from (CFN template, UMD UI bundle, any source zip) — the publisher's artifacts bucket for an open-source feature, the seller bucket for a marketplace one. `getFeatureLaunchUrl` pre-fills it in the quick-create URL alongside `MainStackName`; those two are the only parameters it sets. The artifact prefix and version are **baked into the published template** by the publisher rather than passed as parameters, because CloudFormation's Update wizard drops a newly added parameter. |
| Pipeline hooks | `patterns/unified/` (`PipelineHooksDispatcherFunction` + `preprocessing` / `postprocessing` / `postHook` config) | Lets features inject Lambdas at the `preprocessing` and `postprocessing` points (which bracket the pipeline) plus five post-step extension points in between. Inert when no hooks are registered. |
| Feature stack | standalone CFN template published by the author via `idp-feature-cli publish` | Creates the feature's own resources + registers into the main stack |

### API surface

| Operation | Auth | Purpose |
|-----------|------|---------|
| `listCatalogFeatures: [CatalogFeature]` | Cognito user | Features published to the feature bucket (includes not-yet-installed) |
| `listInstalledFeatures: [InstalledFeature]` | Cognito user | Features whose stack has been launched & registered |
| `checkFeatureEntitlement(featureId): FeatureEntitlement` | Cognito user | `NONE` / `ACTIVE` / `EXPIRED`, with `expiresAt` + `source`. Returns `ACTIVE`/`auto` in auto-subscribe mode. |
| `getFeatureLaunchUrl(featureId): FeatureLaunchUrl` | Cognito user (Admin for launching) | Pre-signed CFN quick-create URL; on a Terraform host, `deploymentTool: terraform` and no URL |
| `getExtensionTerraformConfiguration(featureId, action): ExtensionTerraformConfiguration` | Admin group | Terraform host only: the root configuration and commands that install, update or uninstall the extension from your own pipeline |
| `startExtensionTerraformRun(featureId, action): ExtensionTerraformRun` | Admin group | Terraform host with the runner on: start the extension Terraform runner (409 while a run for the extension is in progress) |
| `getExtensionTerraformRun(featureId, runId, logToken): ExtensionTerraformRun` | Admin group | A runner run's status and the next page of its log |
| `subscribeFeature(featureId): FeatureEntitlement` | Admin group | Calls the marketplace/simulator admin API (errors in auto-subscribe mode) |
| `unsubscribeFeature(featureId): FeatureEntitlement` | Admin group | Calls the marketplace/simulator admin API |
| `registerFeature(input): InstalledFeature` | IAM (feature stack CR) | Feature stack registers itself on create |
| `registerFeatureHooks(input): FeatureHooksRegistration` | IAM (feature stack CR) | Feature stack registers pipeline hooks |

Each operation is reached through the REST API dispatcher (`POST /op/<operation>`) or, for the IAM-authorized ones, by direct Lambda invocation from the feature stack's custom resource, and is backed by a Lambda under
`feature-platform/main-stack-extensions/lambdas/`.

## Pipeline hooks

Features can inject custom Lambdas at extension points in the unified
processing workflow. There are two kinds:

- **Two standalone single-hook points** that bracket the pipeline:
  - **`preprocessing`** — runs **FIRST** on a run that starts at the beginning,
    before the BDA/pipeline routing decision, so it fires in both processing
    modes and even when OCR is disabled. It operates on the *source document* (before any OCR output
    exists) and can **halt** the execution by returning `halt: true` — used by
    the [PII Anonymization extension](extensions/pii-anonymizer.md) to
    short-circuit an original whose only purpose was to spawn a redacted copy.
    While it runs, the document's status shows **`PREPROCESSING`**.
  - **`postprocessing`** — runs **LAST**, after evaluation and before the
    workflow's terminal state, also on the shared tail so it fires in both
    processing modes. It operates on the *finished document*, and a mutation
    there is the last word: it reaches the persisted tracking row, the
    reporting/Athena rows, and the UI.
- **Five post-step points** — `postOcr`, `postClassification`,
  `postExtraction`, `postRuleValidation`, `postSummarization` — invoked after
  the corresponding step. (`postAssessment` was removed in v0.6 when
  assessment folded into extraction.)

At each point the Step Functions workflow invokes
`PipelineHooksDispatcherFunction`, which runs any hook Lambdas registered for
that point.

### When hooks fire

A hook fires when a run **does** the step it belongs to. Every run has a run plan
that says where it starts and which optional steps it skips, so not every run
passes every hook point:

| Run | Hook points it passes |
|---|---|
| A new upload, or a reprocess from the beginning | Every point of the document's processing mode, up to the point where the run ends |
| A reprocess from a later step | The points of the start step and of every later step. `preprocessing` is not among them |
| The run after a **completed review** | `postRuleValidation`, `postSummarization`, `postprocessing` |
| The run after a **completed review** that extracts sections again (Pipeline mode: the reviewer added a section or changed a section's pages, or a section has no extracted values) | `postExtraction` for each section it extracts, then `postRuleValidation`, `postSummarization`, `postprocessing` |
| The run after a review is **sent back** | The points of classification and of every later step in Pipeline mode; every point in Blueprint mode, where the run starts at the beginning |
| The run after a review is removed or skipped | `postRuleValidation`, `postSummarization`, `postprocessing` |
| A **rejected** review | None: the document is recorded as rejected without a Lambda invocation |

- A step the run plan **skips** fires no hook. A step the **configuration** turns
  off (summarization disabled, no policy rule validation) still fires its hook.
- A run that ends by **holding the document in a review queue** stops after
  `postRuleValidation`: policy rule validation runs before review routing, so that
  routing rules can read its verdicts. `postSummarization` and `postprocessing`
  fire on the run after the review. A reviewed document therefore passes
  `postRuleValidation` twice: before the review, and after it on the corrected
  values.
- `preprocessing`, `postOcr`, `postClassification` and `postExtraction` fire once
  per document unless it is reprocessed or sent back from one of those steps, or a
  completed review extracts a section again, which fires `postExtraction` for that
  section.
- A run after a completed review that extracts sections again applies the review
  **after** the extraction: the corrections the reviewer saved for those sections
  are set on the newly extracted values, and then policy rule validation runs.
  `postExtraction` therefore sees the new values before the corrections are on
  them, and `postRuleValidation` sees them with the corrections.

The payload says which run this is, in three fields (see the hook Lambda
contract below): `runKind`, `startStep` and `reviewed`. Every hook of a run after
a completed review receives `runKind` `review_completed`. `reviewed` is `true` when
that run starts at `apply_review_changes`, and `false` when it starts at
`extraction`: the newly extracted values are not confirmed by a reviewer.

<a id="hook-points-by-processing-mode"></a>
### Not every hook point exists in every processing mode

Three of the seven points exist **only on the Pipeline branch** of the state
machine. In Blueprint mode (`use_aws_blueprints: true`) there is no state to invoke the
dispatcher from, so a hook registered at one of them **never runs at all** —
including a hook that declares `onError: fail`.

| Hook point | Pipeline mode (`use_aws_blueprints: false`) | Blueprint mode (`use_aws_blueprints: true`) |
|---|---|---|
| `preprocessing` | ✅ runs (first, before the routing decision, on a run that starts at the beginning) | ✅ runs |
| `postOcr` | ✅ runs | ❌ **no such state — hook never invoked** |
| `postClassification` | ✅ runs | ❌ **no such state — hook never invoked** |
| `postExtraction` | ✅ runs (inside the `ProcessSections` Map, or for a document of more than 30 sections in each section's child execution of `ProcessSectionsDistributed`) | ❌ **no such state — hook never invoked** |
| `postRuleValidation` | ✅ runs | ✅ runs (shared tail) |
| `postSummarization` | ✅ runs | ✅ runs (shared tail) |
| `postprocessing` | ✅ runs | ✅ runs (shared tail) |

BDA performs OCR, classification and extraction inside a single Bedrock Data
Automation invocation, so the workflow has no separate OCR, classification or
extraction step to hook after. A hook at one of those three points still **does
not run** in Blueprint mode — that part is inherent to the architecture. What the
system does is tell you, in three places, rather than leave the registration
looking healthy:

| When | What happens |
|---|---|
| A feature stack registers a hook (`registerFeatureHooks`) while the active config has `use_aws_blueprints: true` | **`onError: fail` is refused** — the registration errors and the feature stack's install fails, naming the point and the remedies. Any other policy is accepted with a warning on the response and in the install log. A hook registered `enabled: false` is not a gate anywhere, so it is not refused. |
| A feature installs a hook inside its **config preset** (`applyFeatureConfigPreset`) — the path both bundled extensions use, so that the hook travels with the classes it belongs to | Same split, judged against the preset merged over the host default: a `fail` registration at an unreachable point fails the install, an advisory one warns. |
| A configuration is saved through the Configuration UI / `updateConfiguration`, or validated by `idp-cli config-validate` / `config-upload` | Same split. The save-time check is scoped to **what the write changes** — the hook registration for that point, or `use_aws_blueprints` itself. Editing an unrelated field does not fail because of a hook that was already stored, and the automated BDA blueprint↔class synchronisation (which sends only `classes`) is unaffected. |
| Every document, at runtime | The `preprocessing` dispatch — the one invocation ahead of the routing decision, so it happens in both modes — lists every hook the chosen branch will not reach at `$.HookResults.preprocessing.Payload.unreachableHooks`, and logs each one. It reads the mode from the **document**, the same value the routing Choice switches on, so a `use_aws_blueprints` flip made *after* the hook was registered is caught here. |

Three write paths are deliberately outside the refusal, and the runtime report is
what covers them. **Resetting a profile to `default`** and **restoring a profile
revision** both replay a configuration that was already stored as a whole, so
`use_aws_blueprints` and the hook travel together and no new combination is created; refusing
either would also make the escape hatch unusable — there is no way to edit a
`default` row or a stored revision before replaying it. The **`CustomConfigPath`
custom resource** at stack create/update is the third, where a refusal would fail
the deployment. A configuration already stored in this shape also still *loads* —
the checks are write-time, because failing to deserialize a stored record would
break every Lambda that reads the configuration.

One write form that is **not** exempt, because it is a hook registration in
disguise: a delta of `{"ocr": null}` means "restore this section from `default`",
which copies the default's `postHook` list into the profile. That is judged like any
other hook write.

`unreachableHooks` in the execution history looks like this — one entry per hook,
naming the hook, the point, its policy and the branch that skipped it:

```json
{ "hookPoint": "postOcr", "featureId": "pii-redactor", "onError": "fail",
  "arn": "arn:aws:lambda:...:function:redact", "processingMode": "bda",
  "message": "Hook pii-redactor is registered at postOcr with onError=fail, but the bda processing mode has no postOcr state, so this hook is NOT invoked for this document and its onError policy cannot gate it. Register it at `preprocessing` (which runs in both modes) or run the pipeline mode." }
```

If you are relying on a hook to **gate** the pipeline (PII redaction, a
compliance check), register it at `preprocessing`, which runs in both modes ahead
of the routing decision. To keep a hook in the configuration without it gating
anything in this mode, set `enabled: false` on it — the least drastic of the
remedies, and editable by an Admin in the View/Edit Configuration UI (hook
settings are Admin-only; see [Routing rules and other Admin-only settings](./rbac.md#routing-rules-and-other-admin-only-settings)). Mapping the three points
onto BDA's own output boundaries — so that a `postOcr` hook could run against BDA's
OCR output — needs a semantics decision per point and remains open under
[#982](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/982).

**Inert by default** — hooks are stored inline in each configuration profile,
and the dispatcher reads them from the profile the document is processed under
(the active profile unless another was chosen at upload). With none registered the dispatcher returns after a single DynamoDB
read and the pipeline is unchanged.

**`preprocessing` / `postprocessing` shape** — each is a standalone top-level
config section holding ONE flat hook (no list; the hook's own settings travel in
generic `args` key/value pairs, keeping the platform hook-agnostic). An Admin
can edit both in the View/Edit Configuration UI (they are Admin-only; see
[Routing rules and other Admin-only settings](./rbac.md#routing-rules-and-other-admin-only-settings)) — Preprocessing appears just above
OCR, Postprocessing just below Evaluation:

```yaml
preprocessing:
  enabled: true               # default false
  featureId: pii-anonymizer   # owner label (for traceability)
  arn: <hook-lambda-arn>      # Lambda to invoke
  onError: fail               # continue | fail — use fail when the hook MUST
                              # gate processing (a failure ends the execution
                              # via a terminal Fail state; it never falls
                              # through to processing the unprocessed original)
  args:                       # hook-specific settings, opaque to the platform
    - { key: mode, value: redactcopy_and_stop }
  allowDocumentUpdate: true   # default true — see "Modifying the document"

postprocessing:
  enabled: true               # default false
  featureId: my-delivery      # owner label (for traceability)
  arn: <hook-lambda-arn>      # Lambda to invoke
  onError: continue           # continue (recommended) | fail — `fail` marks an
                              # otherwise-successful document FAILED, so use it
                              # only when the hook genuinely gates delivery
  args:
    - { key: endpoint, value: "https://erp.example/ingest" }
  allowDocumentUpdate: true   # default true
```

Because each is a *single* hook, only one feature can own it — the host refuses
a registration that would overwrite another feature's hook, rather than silently
disabling it.

**`postHook` entry shape** (per step, inline in a configuration profile):

```yaml
extraction:
  postHook:
    - featureId: my-feature     # owner label (for traceability)
      arn: <hook-lambda-arn>    # Lambda to invoke
      order: 100                # lower runs first within a point (default 100)
      onError: continue         # continue | skip-remaining | fail (default continue)
                                # fail aborts the document in a terminal Fail
                                # state — see "onError: fail" below
      enabled: true             # default true
      allowDocumentUpdate: true # default true — may this hook return an
                                # `updatedDocument`? Set false to pin it to
                                # observe-only (see "Modifying the document")
```

**Hook Lambda contract** — invoked synchronously (`RequestResponse`) with:

```json
{ "hookPoint": "postExtraction", "featureId": "my-feature",
  "document": { ... }, "section": { ... }, "executionArn": "arn:aws:states:...",
  "args": [ { "key": "...", "value": "..." } ], "argsMap": { "...": "..." },
  "runKind": "new_upload", "startStep": "beginning", "reviewed": false }
```

| Field | Value |
|---|---|
| `runKind` | Why the run exists: `new_upload`, `reprocess`, `saved_edits` (Process Changes after edits), `review_completed`, `review_rejected`, `review_skipped` (a review that was removed or skipped), `sent_back`, `restart_failed`, `legacy_review`; `unplanned` for a run with no run plan |
| `startStep` | The step the run started at: `beginning`, `classification`, `extraction`, `assessment`, `policy_rule_validation`, `summarization`, `evaluation`, or `apply_review_changes`. The run after a completed review starts at `apply_review_changes`, or at `extraction` when it extracts sections again first |
| `reviewed` | `true` when the document's review was completed and this run does not extract again, so the values the hook sees are the ones a reviewer confirmed. `false` in every other run, including the run after a completed review that starts at `extraction` (`runKind` is then `review_completed` with `reviewed` `false`) and the run of a document that was sent back |

It returns any JSON result (surfaced under `$.HookResults`). A `preprocessing`
hook may include `"halt": true` in its result to end the execution (the
document is marked according to the hook's semantics — e.g.
`REDACTED_SUPERSEDED` for PII redaction). `halt` is **only** actionable at
`preprocessing`; at any later point — `postprocessing` especially — there is
nothing left to skip, so the dispatcher logs it and reports `haltIgnored: true`
rather than appearing to act on it. `onError` controls failure handling:
`continue` (log and proceed), `skip-remaining` (stop later hooks at that
point), or `fail`.

**`onError: fail` aborts the document at every hook point that the active
processing mode actually reaches** — the dispatcher raises a distinct
`HookFatalError`, and each hook state in the state machine catches that error
*before* its `States.ALL` catcher and routes to a terminal `Fail` state
(`PreprocessingHookFailed`, `PostStepHookFailed`, or
`PostExtractionHookFailed`). The document ends FAILED and no later step runs.

A dispatcher fault that is *not* the fail policy (a timeout, a crash, or a
configuration row it could not read) follows the `States.ALL` catcher. At the
post-step points that catcher asks the dispatcher whether any hook at that point
declares `onError: fail`. If one does, the document fails with `HookFailClosed`,
because nothing confirms the gate ran. If none does, the document continues
unmodified, so a fault in a hook that only observes does not discard an
otherwise-good document. That check is itself a dispatcher call: if it cannot
complete after its retries, the document fails at every post-step point, with or
without a gate, because whether a gate exists is then unknown. See the
[developer guide](feature-platform-developer-guide.md#optional-pipeline-hooks) for the states
involved.

⚠️ **"Every hook point" means every point that exists in the mode you are
running.** In Blueprint mode (`use_aws_blueprints: true`) the state machine has no `postOcr`,
`postClassification` or `postExtraction` state, so the dispatcher is never
invoked for those points and a `fail` policy registered there cannot abort
anything. Registering one is refused outright, and any hook the running branch
will not reach is listed at
`$.HookResults.preprocessing.Payload.unreachableHooks` on every execution — see
[Not every hook point exists in every processing
mode](#not-every-hook-point-exists-in-every-processing-mode).

**When a `fail` policy does abort, the document shows only `FAILED`.** The
tracking row and the UI carry the terminal status and nothing else — the hook's
`featureId` and the underlying error are in the Step Functions **execution
history**, on the `ExecutionFailed` event, whose `cause` names the failing hook
and point. Open the execution for the document (Document detail → the Step
Functions execution link) to find out *which* hook gated and why.

⚠️ **Before v0.6.9 this only worked at `preprocessing`.** At the other six
points the `States.ALL` catcher matched the dispatcher's failure first and routed
the document *forward*, so `onError: fail` was silently inert: a gating hook —
PII redaction being the case that matters — could fail and the document would be
processed anyway, with nothing to signal it
([#919](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/919)).
If you have a hook relying on `fail` to gate, re-deploy on v0.6.9 or later and
re-check any documents processed since the hook was registered.

**At `postprocessing`, prefer `onError: continue`** (the default). By the time it
runs, every expensive step has succeeded and the output objects are written, so
`fail` turns a delivery-integration error into a FAILED document. It also runs
*inside* the execution: a slow hook adds directly to per-document latency and
holds its concurrency slot until it returns. For fire-and-forget downstream
delivery that must not do either, use the
[EventBridge post-processing hook](post-processing-lambda-hook.md) instead —
the two mechanisms coexist and are compared there.

**Human review and `postprocessing`.** A document held in a **review queue** does
not reach `postprocessing` while it waits: its run ends at the Review Routing step,
and the hook fires once, on the run after the review. That run carries `reviewed:
true` when the review was completed and no section was extracted again, and
`reviewed: false` when it extracted sections again: the document can then be
placed in a review queue once more, and the hook fires on the run after that
review. A rejected document never reaches it.

A document reviewed **outside a review queue** (review is enabled in its
configuration while the Default review queue is disabled; see
[When the Default queue is off](human-review.md#when-the-default-queue-is-off)) is
not held: its first run goes on to the end, so the hook fires while the review is
pending, and fires again when the document is processed again after the review
(`runKind: legacy_review`). For those documents the hook decides what to do from
the document's own HITL fields — `hitl_status`
(`PendingReview` | `InProgress` | `Completed` | `Skipped`), `hitl_triggered`,
`hitl_sections_pending`, `hitl_sections_completed`, and `hitl_metadata`. Note
these are **omitted when falsy**, so treat an absent field as "no HITL": gate
delivery on `hitl_status in (None, "Completed", "Skipped")` rather than
inspecting `hitl_status == "PendingReview"` alone. Keep the hook idempotent
either way: a reprocess passes it again.

**Modifying the document (optional)** — a hook is not limited to observing. To
change what the *next* workflow step consumes, return the modified document
under `updatedDocument`:

```json
{ "updatedDocument": { ...document... }, "myOwnField": "whatever" }
```

This is how a hook injects business logic into the pipeline itself —
relabelling a section's classification, adding or dropping sections, correcting
extracted attributes, adjusting confidence alerts, or appending metering — as
opposed to only rewriting the S3 objects the document points at.

The document may be returned either **inline** (the dispatcher spills it to the
working bucket for you) or as a **compressed reference** the hook wrote itself
(`{compressed: true, s3_uri, document_id, sections, num_pages, config_version}`),
which has no size ceiling. Use
[`idp_common.hooks`](feature-platform-developer-guide.md#writing-a-mutating-hook)
to get the round-trip right in two calls.

Omit `updatedDocument` and nothing changes — the document passes through
byte-identical, which is why every hook written before this capability existed
keeps working unmodified.

Guardrails the dispatcher enforces (a violation is **refused**, leaving the
document at its pre-hook value and recording the reason in
`$.HookResults.<point>.Payload.results[].documentUpdateRejected` — it never
fails the workflow):

| Rule | Why |
|---|---|
| The document's identity is immutable: `id`, `input_key`, `input_bucket`, `output_bucket`, `workflow_execution_arn`, `test_set_id` and `submission_source` | The tracking-table row, the input a step reads and the output S3 prefixes are keyed off them, the row names the execution, and the test set and submission source decide which document list the row appears in. They are checked on the document a later step will load. An inline document is checked on the fields it sets, so setting one to another value, or to null or an empty string, is refused, and a field it omits is written as the run's value. A compressed reference is checked on its own fields and on the stored body it points at, where an absent field counts as unset, so a body written without `test_set_id` or `submission_source` (as an `idp_common` older than v0.6.5 writes) is refused for a document that has them; an absent `id` is read as `input_key`. The dispatcher puts the identity on the reference it returns, and `Document.decompress()` refuses a stored body that disagrees with it. A hook that needs a *different* document should spawn one and `halt`. |
| `sections` in a compressed reference must be a list of section-id strings | The workflow's `ProcessSections` Map iterates it directly, so a malformed value would fail the whole execution. |
| `config_version` (the document's configuration profile) is preserved | It resolves hooks for the rest of the pipeline; a changed value is restored (the content change is still honored). |
| A compressed reference's `s3_uri` must be under `compressed_documents/` in the stack's working bucket | Downstream, `Document.decompress()` parses the URI but *discards its bucket*, reading the key against the consumer's own working bucket — so an unconstrained URI is a key-injection vector, not just a cross-bucket read. |
| Inline documents are capped at 5 MB | Bounded by Lambda's own 6 MB synchronous response limit. Return a compressed reference instead. |

Some fields the state machine reads by JSONPath are **not** `Document` model
fields, so a hook's load → mutate → return round-trip drops them — and an
absent one fails the execution outright rather than degrading. The dispatcher
back-fills these from the inbound document, and a hook that sets one explicitly
keeps its own value:

- `use_bda`, `bda_project_arn` — the Blueprint/Pipeline routing Choice and the
  blueprint invoke parameters. The same values are also carried under their
  names since the rename, `use_aws_blueprints` and `blueprint_project_arn`, which
  the state machine reads from the next release.
- `num_pages`, `status`, `sections` — the compressed wrapper's own metadata,
  read by `CheckExistingBdaData` and by the states that list the sections for
  `ProcessSections`. The
  `idp_common.hooks` helper and the dispatcher's inline path always emit these;
  the back-fill covers a hand-rolled compressed reference that omits them.

**Keep `metering` and `metering_baseline`.** A document's `metering` holds only
the current run's usage, and `metering_baseline` holds the usage of its earlier runs
(set when the run starts on a reprocessed document). The tracking row stores their
sum and reporting reads `metering` alone, so a hook that rebuilds the document rather
than mutating the one it loaded must carry both over; dropping `metering_baseline`
loses the earlier runs' usage from the document's total, and dropping `metering`
loses this run's from both. Add a hook's own usage to `metering`.

**Write idempotent mutations.** The workflow retries a hook dispatch on
transient Lambda faults, which re-invokes the hook — so a mutation that
*appends* (`classification += "-SUFFIX"`) can apply twice, while one that *sets*
(`classification = "Invoice"`) is safe. Guard append-style logic against
re-application.

Chained hooks at the same point **compose**: hook #2 receives hook #1's
document, in `order`. Set `allowDocumentUpdate: false` on a hook entry to pin it
to observe-only.

**Where a mutation reaches** — the hook point determines scope:

| Point | Document scope | Propagates to |
|---|---|---|
| `preprocessing` | Whole document, pre-OCR | Everything downstream |
| `postOcr` | Whole document + page results | Classification onward |
| `postClassification` | Whole document | The `ProcessSections` Map fan-out (section adds/removes/relabels) and everything after |
| `postExtraction` | **A single section** (runs inside the Map) | Assessment, then `sections[0]` + `metering` are merged into the final document — top-level and page-level changes made here are discarded |
| `postRuleValidation` | Whole document | Summarization, evaluation, final output |
| `postSummarization` | Whole document | Evaluation and the final workflow output |
| `postprocessing` | Whole document, fully processed | Nothing downstream in the workflow — but it *is* the workflow output, so it reaches the persisted tracking row, the reporting/Athena rows, and the UI |

One thing a `postprocessing` mutation **cannot** do is set a terminal status: the
workflow tracker forces `COMPLETED` on a successful execution (only
`REDACTED_SUPERSEDED` is honored, which the preprocessing halt path sets). Record
delivery outcomes in your own store or in the document's `metadata`, not in
`status`.

**Security** — the dispatcher's `lambda:InvokeFunction` is scoped so a hook
Lambda must either carry the `idp:feature-id` resource tag (ABAC, used by
installed features) or follow the `GENAIIDP-*` naming convention; anything else
fails closed with `AccessDenied`.

Features register hooks at install time via the `registerFeatureHooks`
mutation (declared in the manifest's `pipelineHooks` field); admins can also
edit a configuration profile's `postHook` lists directly. See the
[Developer Guide → Pipeline hooks](feature-platform-developer-guide.md#optional-pipeline-hooks).

## Config presets

A feature can bundle an accelerator configuration (custom classes, prompts,
rule-validation policy classes, …) and apply it at install via the manifest's
`configPreset` field. The feature stack calls the host's
`applyFeatureConfigPreset` operation, which writes the preset as a **non-active
[Configuration Profile](configuration-profiles.md) named after the feature** —
`<featureId>`, no version suffix. Each release of the feature is recorded as a
**revision** of that one profile, so an upgrade produces a diff an admin can read
instead of a second profile. (An upgrade that does not change the preset records
nothing at all.) Installation never changes the active configuration — an admin
reviews and activates the preset from the **Configuration** page.

Uninstall calls `removeFeatureConfigPreset`, which deletes `<featureId>` **and**
any legacy `<featureId>-v*` profiles from before this changed, along with their
revision history. If the feature's profile is the active one, `default` is
activated first: a feature's configuration carries that feature's pipeline hooks
inline, so leaving it active after uninstall would point every subsequent document
at deleted hook Lambdas.

This is how a vertical feature ships "the configuration it needs" alongside its
UI and hooks. See the
[Developer Guide → ship a configuration preset](feature-platform-developer-guide.md#optional-ship-a-configuration-preset).

> **Extensions that write the ConfigurationTable directly** (rather than calling
> `applyFeatureConfigPreset`) did not get this fix, and a Delete handler that
> removes only the current release's profile leaves every earlier release's profile
> orphaned — undeletable from the Web UI if it was written `Managed`. Such an
> extension should write `Config#<featureId>` (no version suffix) and, on Delete,
> remove that profile **and** any legacy `<featureId>-v*` rows — preferably by
> invoking the host's `removeFeatureConfigPreset`, which also drops each profile's
> revision history. To clear profiles already orphaned, use
> `idp-cli config-delete` (the Web UI refuses stack-managed profiles; the CLI warns
> and proceeds).

## Bundled extensions

`idp-cli publish` builds every extension listed in
`config_library/extensions-oss.yaml` and adds it to the generated `catalog.json`,
so each one appears on the **Browse catalog** page, ready to install. The list is:

| Extension | featureId | What it is |
| --------- | --------- | ---------- |
| [Sample: Document Status (feature add-on)](extensions/sample-document-status.md) | `docs-by-status` | Sample. The minimal contract: UI bundle, Cognito-auth HTTP API over the tracking table, registration. |
| [Sample: Health Insurance Review](extensions/sample-health-insurance-review.md) | `sample-health-insurance-review` | Sample use-case add-on. An advanced vertical: a bundled config preset, a `postRuleValidation` pipeline hook computing claim status, host-GraphQL Rules Discovery, and a multi-route feature API — built on [rule validation](rule-validation.md). |
| [PII Anonymization](extensions/pii-anonymizer.md) | `pii-anonymizer` | A `preprocessing` pipeline hook that redacts PII from source documents before the classification and extraction models see them, with a Config Pairing wizard and a Redaction Report API. Experimental. |
| [Test Set Generator](extensions/idp-data-generator.md) | `idp-data-generator` | Generates labeled synthetic test sets with SEED on an AgentCore Runtime; powers Quick Start generation and Test Studio's **Generate Synthetic Data**. |
| [Test Set - ConfBench](extensions/confbench-testset.md) | `confbench-testset` | Ingests the amazon/ConfBench benchmark into Test Studio on demand, by size tier or individual noise variant. |
| [Decision Model: Strands Decider](extensions/decision-model-decider.md) | `decision-model-decider` | Installs the Strands Decider as a Lambda function, from the container image the publish built, and an inactive configuration profile that selects it for section classification. |

The two whose display names start with `Sample:` are **samples** — reference
implementations for feature authors, not production products. They set
`showInNav: false`, so they appear on the **Browse catalog** page rather than as
nav entries until installed. In particular, *Sample: Health Insurance Review* is a
minimal demo of a use-case extension; it is **not** the planned Claims Processing
marketplace product.

## Deployment

```bash
# Default — feature platform on, auto-subscribe mode (no entitlement endpoint)
idp-cli deploy --stack-name my-idp --admin-email admin@example.com
```

```bash
# Bolt entitlement checks onto a running stack (no rebuild) — deploy the
# standalone marketplace-simulator separately, then point the stack at it:
idp-cli deploy --stack-name my-idp \
  --parameters FeaturePlatformSimulatorEndpoint=https://simulator.example.com
```

The default brings up:

- the main IDP stack,
- the `InstalledFeatures` DDB table + feature-platform Lambdas,
- `catalog.json` in the ConfigurationBucket, listing the [bundled extensions](#bundled-extensions).

### Extension parameters from the CLI

`idp-feature-cli deploy` installs or updates one extension on a running host, and
takes the extension template's parameters as `idp-cli deploy` takes the host's:

```bash
idp-feature-cli deploy --template-url <extension template URL> \
  --host-stack-name my-idp \
  --parameters "CoreWorkflowsIamApiUrl=https://api.example.com/v1,CoreWorkflowsIamApiId=abc123"
```

A key the template does not declare is refused with the list of keys it takes.
On an update, every parameter not given keeps its current value, so re-running the
command without `--parameters`, or with only the one value that changes, leaves the
others as they are. `deploy-pack` takes `--parameters` for its wrapper the same way,
and with `--terraform` `deploy` keeps the values in the extension's root configuration.
The rules, including how `deploy-pack` moves a republished wrapper's defaults, are in
[Template parameters](feature-platform-developer-guide.md#template-parameters---parameters).

### Installing, updating and uninstalling from the Extensions page

Install and Update open one dialog on either kind of host, offering every way the
host has to do the action. Nothing in the dialog changes the account until you
confirm a run, or run the console's or the command's action yourself.

| | Host deployed with CloudFormation | Host deployed with Terraform |
|---|---|---|
| Run in this account, from the web UI, with no AWS console access | not offered | **Run in this account**, when `EnableExtensionTerraformRunner=true` |
| Open in the console, or get the configuration | **In the CloudFormation console**: the pre-filled stack, which runs with your own console permissions | **Terraform configuration**: the root configuration for your own pipeline |
| A command for a terminal | **From a terminal**: `idp-feature-cli deploy` | the `idp-feature-cli deploy --terraform` command, in the Terraform configuration tab |

Every value of the command is filled in by the host (the template URL, the host's
name, the Region, the stack name or the Terraform directory and state location), so
it can be pasted as it is. What the host cannot know is said in text beside it, never
as a placeholder inside it. The host does not read the extension template's own
parameters, so a parameter with no default is not in the CloudFormation command: the
dialog says to add it with `--parameters Name=value`, without which CloudFormation
refuses to create the stack. On a CloudFormation host an extension is uninstalled by
deleting its stack in the CloudFormation console; the page offers no uninstall there.

### Extensions on a Terraform host

A host deployed with Terraform (see [Terraform Deployment](terraform.md)) publishes
`/idp/<StackName>/HostDeploymentTool = terraform` beside its
`/idp/<StackName>/ContractVersion`, and its extension pages never open the
CloudFormation console. Install, Update and Uninstall open a dialog with two tabs.
Each extension's module is published beside its template: `idp-cli publish
--terraform` publishes one for every bundled extension, and `idp-feature-cli publish
--terraform` for an extension published on its own.

- **Terraform configuration**, always. It shows the root configuration that installs,
  updates or uninstalls the extension from your own pipeline: `main.tf`, whose module
  block points at the extension's published module zip with
  `?checksum=sha256:<hex>` (so `terraform init` refuses a zip whose SHA-256 differs
  from the one published beside it in its `.sha256`), `terraform.tfvars` with the
  host's values (the host's name, the extension's artifacts bucket, its name
  `<StackName>-feature-<id>`), a `backend.tf`, the commands, and the
  `idp-feature-cli deploy --terraform` command that does the same. With the runner
  on, `backend.tf` is the runner's own state location (its bucket, the key
  `extensions/<StackName>-feature-<id>/terraform.tfstate`, the host's KMS key and
  S3-native locking, `use_lockfile`, Terraform or OpenTofu 1.10 or later), `main.tf`
  tags every resource `idp:extension-runner=<StackName>` as the runner does, and the
  command passes `--terraform-state runner`; see
  [One state per extension](#one-state-per-extension). With the runner off, the host
  keeps no state location, so `backend.tf` is a commented S3 backend you can fill in
  with a bucket of your own, and the command keeps the state in its default
  directory, `./idp-feature-terraform/<StackName>-feature-<id>`.
  You copy or download the files; nothing is applied in the account. These are the
  files `idp-feature-cli deploy --terraform` writes, apart from the module source,
  which the CLI downloads and checks itself
  ([Terraform hosts](feature-platform-developer-guide.md#terraform-hosts---terraform)).
- **Run in this account**, when the host was deployed with
  `EnableExtensionTerraformRunner=true` (default `false`). An Admin confirms the
  action and an ECS Fargate task, the extension Terraform runner, runs `terraform
  init`, `plan` and `apply` (or `destroy`) of the same module in the account, while
  the dialog shows its status and log. Only one run per extension at a time; the
  dialog follows a run already in progress. The runner refuses a plan that deletes or
  replaces a resource holding data. It refuses to install the Strands Decider and the
  Test Set Generator, whose templates name a resource outside the
  `<StackName>-feature-*` names it may create (the decider function the host's
  decision-model routing reads, and a log group under Lambda's own prefix); apply
  their Terraform configuration from your pipeline. It manages an extension whose
  state is in its own state location, which is where it, the Terraform configuration
  and `idp-feature-cli deploy --terraform --terraform-state runner` all keep it. An
  extension installed with CloudFormation is updated and uninstalled through its
  stack. One installed from the command line with its state elsewhere is refused,
  and the refusal names the `idp-feature-cli` command, filled in, that does the
  action from the directory it was installed from and moves its state to the
  runner's, after which the runner manages it too. A state location holding no
  resources, such as one an earlier uninstall emptied, counts as no state there, and
  one that cannot be read as a Terraform state is a refusal. An uninstall, by the
  runner or by the command, removes the state, its lock file and the recorded module,
  so a later install starts from nothing. An install or update whose apply fails is planned and applied once
  more after 30 seconds before the run is recorded as failed, because IAM can refuse
  to pass a role the apply created a few seconds earlier, and Terraform does not
  retry that refusal. A run that fails part way leaves its state, so starting the same
  action again (the dialog offers it) continues from where it stopped; an install
  started again after an uninstall failed part way re-applies the extension, which
  can then be uninstalled.

**An extension whose release has no Terraform module.** A Terraform host publishes its
values in Parameter Store only, so an extension release that reads the host's
CloudFormation exports (its catalog entry does not list `ssm` in `hostValueSources`)
publishes no Terraform module and cannot be installed there. Its page says it is
**not yet available for Terraform deployments** and offers no install or update;
the configuration and the runner refuse it with the same message, before reading
anything. A module pointer S3 reports as missing is reported the same way, as a
release that publishes no Terraform module, and so is the `AccessDenied` a seller's
bucket answers for a missing object, because it is read unsigned and cannot be listed.
An `AccessDenied` from the host's own artifacts bucket is reported as it is, since there
it means the deployment's role cannot read the object.

#### One state per extension

The runner, the generated configuration and `idp-feature-cli deploy --terraform
--terraform-state runner` keep an extension's state in one place: the runner's state
bucket, which the host publishes as `/idp/<StackName>/ExtensionTerraformStateBucketName`
when the runner is on. So an extension installed any of the three ways can be updated
or uninstalled with either of the others. The command records the module it applied
beside the state, as the runner does, so the runner's next update guards what that
release protects and its uninstall destroys with it. See
[Terraform hosts](feature-platform-developer-guide.md#terraform-hosts---terraform) for
what the command does with a state already in its directory.

All three also apply the same values, so none of them plans a change to what another
applied. The runner puts a permissions boundary on every role an extension creates:
the host's `PermissionsBoundaryArn`, or, without one, the boundary policy the host
creates for the runner. The host publishes that boundary as
`/idp/<StackName>/ExtensionTerraformPermissionsBoundaryArn` beside the state bucket.
The generated configuration and its command carry it (the command as
`--permissions-boundary-arn`), and `--terraform-state runner` reads it from the host,
so the command applies it with or without the option. The tag the runner's role
requires, `idp:extension-runner=<StackName>`, is on every resource from the first
apply, an extension's HTTP API included.

What a caller chooses is the extension and the action. The module is the one the
host's catalog names, read only from where the release published its extensions (or
a marketplace extension's seller bucket in the host's Region), and checked against
its pointer and its `.sha256` both by the API and again by the task. That check
proves the zip is the one published there, intact; it is not a pin against the
publisher, because the pointer, the `.sha256` and the zip come from the same bucket,
so whoever can write that bucket (the release's publisher, or a marketplace seller)
decides what a run applies. The values the module is given are the host's.

**The runner's resources**, created only on a Terraform host with the runner on: an
ECS cluster and task definition (arm64, 1 vCPU, 4 GB), whose image is built when the
release is published, with Terraform 1.17.1 and the `hashicorp/aws`, `hashicorp/random` and
`hashicorp/time` providers pinned and checksum-verified, so a run downloads nothing
from a registry; an S3 bucket for the state, one object per extension, encrypted with
the host's key, versioned and retained when the host is deleted; a DynamoDB table of
runs; a log group; and two roles. With `DeployInVPC=true` the task runs in the host's
subnets (the egress subnets when the host has them, since a run calls IAM) with the
host's Lambda security group; otherwise it runs in the account's default VPC with a
public IP. No CodeBuild project is created.

**The runner's network requirement.** The task pulls its image from ECR and calls
IAM, S3, Lambda and the other services an extension module uses, so it needs a path
to the public AWS endpoints: either a public IP behind an internet gateway, or a NAT
gateway. IAM has no VPC endpoint in most Regions, so VPC endpoints alone are not
enough. On a host with `DeployInVPC=true` that path is the host's subnets' route to a
NAT gateway, which you provide. On a host not in a VPC it is the default VPC's
internet gateway, which VPC Block Public Access blocks in its `block-ingress` and
`block-bidirectional` modes. Before it starts a task there, the runner reads that
setting and its exclusions. It runs the task only in default subnets an exclusion
covers that lets the task's traffic through (all of them when the exclusion is on
the default VPC): under `block-ingress` that is an `allow-bidirectional` exclusion,
because `allow-egress` applies only under `block-bidirectional`, where either mode
works. When no subnet is covered it refuses the run and names the remedies: an
exclusion of the right mode for the default VPC or one of its default subnets
(left out when an organization policy forbids exclusions), a redeploy with
`DeployInVPC=true` in subnets with a NAT gateway, or applying the generated
Terraform configuration from your own pipeline. It does not read route tables, so a
default VPC routed through a NAT gateway is refused as well; deploy such a host with
`DeployInVPC=true` naming those subnets. When the setting cannot be read, the run
starts unchecked.

**What the runner's role may do.** It creates, changes and deletes the resources of
this host's extension modules. Every resource a run creates carries the tag
`idp:extension-runner=<StackName>` (the provider's `default_tags` in the run's root
configuration), and the writes that IAM can condition on a tag need it, on the
request when the resource is created and on the resource afterwards: IAM roles and
managed policies (including `iam:PassRole`), Lambda functions, Step Functions state
machines and ECR repositories; a role is passed to a service only when it carries
the tag. The resources the task role writes directly are named
`<StackName>-feature-*`, apart from the bucket and HTTP API patterns below, and the
host's own state machines and other resources are not named that way. A resource
that carries CloudFormation's `aws:cloudformation:stack-id` tag cannot be written,
tagged or passed at all, which covers the functions, tables, queues and state
machines of an extension installed with CloudFormation. IAM roles are the
exception: CloudFormation does not tag the roles it creates, so a CloudFormation
extension's role named `<StackName>-feature-*` is protected only by its missing
runner tag, and a run's module could tag it and then change its trust or pass it.
The same holds for every resource of an extension installed with `idp-feature-cli
deploy --terraform`, which matches the same names and carries no CloudFormation
tag. What bounds this is which module a run applies (only the one this host's
catalog names, checked against its published sha256), the same trust an install of
that extension through CloudFormation places in its publisher; install each
extension one way only. The rest is scoped by name only: log groups (including
Step Functions' `/aws/vendedlogs/states/<StackName>-feature-*`), DynamoDB tables,
SQS queues, SNS topics, CloudWatch alarms and Lambda event source mappings to
`<StackName>-feature-*`; S3 bucket configuration to `*-feature-*` and
`*-cfnbridge-*`, because the module lower-cases and truncates bucket names, with
object deletes only in `*-cfnbridge-*` buckets (which Terraform empties before it
deletes one) and no object reads or writes; API Gateway HTTP APIs to `/apis/*`,
because their ARN carries an id. The bucket and HTTP API patterns are not limited to
this host: they reach the extension buckets of other IDP deployments in the account,
any bucket whose name contains `-feature-`, and every HTTP API in the Region (the
host's own API is a REST API, which the role cannot reach).

Creating a role, and putting, attaching or detaching its policies, is allowed only
for a role that carries the extension role boundary: the host's
`PermissionsBoundaryArn` when it has one, or else `ExtensionRoleBoundaryPolicy`,
which this stack creates. That boundary is the effective reach of the code a run
installs, since a run can create a function, give it a role under the boundary and
invoke it. It allows the services extension functions call, including data access
(`s3:*`, `dynamodb:*`, `sqs:*`, `sns:*`) to any resource, so to the host's document
buckets and tables, which extensions read and write. It does not allow changing a
bucket, table, queue, topic or log group that is not the extension's own (their
policies, encryption, lifecycle, retention or existence), KMS beyond encrypting,
decrypting, describing and granting a key to an AWS service, Cognito, or EventBridge
beyond sending events. It allows Lambda only on the extension's own tagged functions
and the host's `<StackName>-fp-*` install hooks, never a function tagged
`idp:api-resolver`, starting only tagged state machines, passing only tagged
extension roles, and no IAM permission write. An extension that calls a service outside that list fails until
the list grows; a host boundary replaces it. The task role denies removing a
boundary and assuming any role. It may attach only AWS managed service-role policies
and the extension's own managed policies, read the host's values under
`/idp/<StackName>/`, and use the host's key. Only the Admin group can start a run,
through the API; the task role is assumable only by ECS tasks in the account.

### Permissions to install an extension

An extension reads the host's values (its User Pool, bucket names, key and so on)
from Parameter Store at `/idp/<stack name>/<Name>`, so installing one reads them
twice, as two principals, both on
`arn:<partition>:ssm:<region>:<account>:parameter/idp/<stack name>/*`:

- The identity running `idp-feature-cli deploy` needs `ssm:GetParameter`. It reads
  `/idp/<stack name>/ContractVersion` before anything is created, on every host and
  also when it passes a CloudFormation service role with `--role-arn`. Without the
  grant the command stops and names the permission, the ARN and the identity; it
  does not install the extension against the host's exports instead. With
  `--terraform` it also reads `/idp/<stack name>/ContractRevision` and, from a host
  of revision 4 or later, `/idp/<stack name>/LoggingBucketName`, the bucket the
  module's custom-resource bridge bucket logs its access to (see
  [The bridge bucket's access log](feature-platform-developer-guide.md#the-bridge-buckets-access-log)).
- The principal CloudFormation creates the extension as needs `ssm:GetParameters`
  to resolve the values: the service role passed with `--role-arn` or chosen in the
  console, or else the identity itself. This applies to an install from the web
  UI's **Install** and **Update** links too, which open the console as the
  signed-in identity.
- The same principal, the one that creates the extension's resources (or the
  identity running `--terraform`), turns on its HTTP API stage's access log, and
  API Gateway documents the CloudWatch Logs delivery actions that needs:
  `logs:CreateLogDelivery`, `logs:GetLogDelivery`, `logs:UpdateLogDelivery`,
  `logs:DeleteLogDelivery`, `logs:ListLogDeliveries`, `logs:PutResourcePolicy`,
  `logs:DescribeResourcePolicies` and `logs:DescribeLogGroups`, none of which takes
  a resource ARN. The example service role holds `logs:*`, and the host's extension
  Terraform runner holds them.

The example service role in `iam-roles/cloudformation-management/` holds `ssm:*`,
and the `PassRolePolicy` its stack creates for deploying identities grants the
first read. The details are in
[Permissions to install an extension](feature-platform-developer-guide.md#permissions-to-install-an-extension).

### An extension as the home page

Two optional parameters make an installed extension the home page of the web
UI, for example for business users who work in one extension and rarely need
the rest of the application:

| Parameter | Default | Effect |
|---|---|---|
| `DefaultFeatureId` | `''` | The `featureId` of the extension that signed-in users land on (`#/features/<featureId>`) instead of the welcome page or the document list. That extension is shown full-bleed: no breadcrumb, a one-line version notice only when an update is available, and its subscription notices only to Admins. |
| `LandingFeatureGroups` | `''` | Comma-separated Cognito group names. A user all of whose groups are in this list, and who is not an Admin, sees a reduced side navigation: the landing extension's own entries first, then a collapsed **Document processing** group holding the navigation they would otherwise see. Has no effect while `DefaultFeatureId` is empty. |

```bash
idp-cli deploy --stack-name my-idp \
  --parameters "DefaultFeatureId=claims-desk,LandingFeatureGroups=Viewer,ClaimsAgents"
```

A value may contain commas: everything up to the next `Key=` belongs to
`LandingFeatureGroups`.

Both reach the web UI through the stack's SSM settings parameter, so a stack
update changes them without a web UI rebuild; users see the change the next
time they load the web UI.

⚠️ `LandingFeatureGroups` changes **navigation only**. It does not change what
any user may open: every route and every API operation authorizes exactly as it
does without it, so a landing-group user who follows a link or types a URL to a
page their groups allow still reaches it. Restrict access with Cognito groups,
not with this parameter. Group names are compared exactly, as Cognito compares
them, and Annotator-only and Reviewer-only users keep their own review-queue
navigation.

The landing extension's entries come from the `nav` field of its registration;
see [Side-navigation entries](feature-platform-developer-guide.md#optional-side-navigation-entries).
An extension that declares none shows no section of its own, and a landing-group
user then sees only the collapsed group.

### Enabling the platform on an existing stack

On a stack **already running 0.6.10 or later**, setting `EnableFeaturePlatform=true`
is a single ordinary update. Nothing else is needed.

Coming from **0.6.9 or earlier** it takes **two separate stack updates**, in this
order:

1. **Upgrade the stack to 0.6.10 or later**, leaving `EnableFeaturePlatform=false`.
2. **Then set `EnableFeaturePlatform=true`** in a second update.

⚠️ Do not combine those two. Both are ordinary updates and neither needs anything
uninstalled, but a single update that changes the template *and* flips the
parameter fails — 0.6.9's main template declares the cross-stack export
`<StackName>-TrackingTableName`, the nested platform stack declares the same name
once enabled, and CloudFormation writes a stack's exports only at the *end* of its
update while a nested stack claims its own during the resource phase. The nested
stack is created first, the name is still held by the parent, and the update rolls
back reporting that the export is already exported by the stack. Splitting it in
two removes the parent's declaration first, so there is nothing left to collide
with when the nested stack claims it.

#### Before upgrading a platform-off stack past 0.6.9

Step 1 above — and the plain upgrade every platform-off stack takes, whether or not
it ever wants the platform — **withdraws** the main stack's
`<StackName>-TrackingTableName` export. On 0.6.9 and earlier that export was live
on a platform-off stack and importable by *any* stack in the same account and
region, so if something imports it the upgrade fails and rolls back. Check first:

```bash
aws cloudformation list-imports --export-name <StackName>-TrackingTableName
```

An empty result (`does not exist` for an unimported export) means nothing to do.
The name is documented solely as a feature-stack reference and nothing in this
repository imports it outside `feature-platform/`, so this is unlikely — the case
worth checking is a **`--headless`** deployment, where the platform is stripped out
and the main stack's export was the only producer, and where hand-wired cross-stack
references are more common. If something does import it, read the name from the
stack's `TrackingTableName` **output** instead (unchanged, and now present in every
configuration) before upgrading.

Upgrading a stack that already has the platform **on** needs no special step,
whatever extensions are installed: from 0.6.10 the nested platform stack keeps
producing exactly the export names it produced before, so nothing is withdrawn
from under an installed extension.

### Updating a host whose extensions read Parameter Store

An extension installed with `HostValueSource=ssm` reads the host's values (its
buckets, User Pool and client, key and so on) from Parameter Store when its stack is
created or updated, and keeps them. A host update that replaces one of those
resources changes the value, CloudFormation does not refuse it, and the extension
keeps the old value until its stack is applied again. Update the host with
`idp-cli`, which handles it:

- `idp-cli upgrade check --stack-name <host> --template-url <url>` names the host
  values the update changes and every installed extension that reads one, from a
  change set of the update that it creates and deletes. A value is reported as
  `will change`, `may change` or `removed`, with its new value where the change set
  states it and "new value unknown until deploy" otherwise.
- `idp-cli deploy --stack-name <host> --template-url <url> --wait` runs the same
  check, refuses the update when an affected extension cannot be applied again
  afterwards, and after the update applies each affected extension again with the
  template its stack runs now and its current parameters, and reports each result.
  `--allow-stale-extensions` updates anyway and prints which extensions and values
  stay stale. `idp-cli deploy --terraform` does the same from the Terraform plan.
  Once the host publishes its values in Parameter Store, the re-apply also switches
  every extension still on `HostValueSource=exports` to `ssm`.
- After an update made in the CloudFormation console (the web UI's **Update**
  link), run `idp-cli upgrade reapply-extensions --stack-name <host>`. It finds every
  extension holding a value other than the one the host publishes now and applies
  it again. The web UI's link lists the extensions that read host values and is
  shown only after an Admin acknowledges that they may keep old values.

Never uninstall and reinstall an extension to pick up a new value: that deletes the
data its stack holds. What the check can and cannot predict, and the permissions it
needs, are in the
[developer guide](feature-platform-developer-guide.md#when-a-host-update-changes-a-host-value).

### Turning the platform off

Set `EnableFeaturePlatform=false` — no platform resources are created, and the
Extensions nav section is empty (apart from the Browse catalog link, whose page
reports no extensions). Three things to know before turning it off:

- **Delete any installed extension stacks first.** They are separate stacks
  outside the main stack's dependency graph, and they read the host's values
  (`WebUIBucketName`, `UserPoolId`, …). One installed with `HostValueSource=exports`
  holds `Fn::ImportValue` references to the host's exports; turning the platform
  off deletes the nested stack that produces those, and CloudFormation does not
  allow an export another stack imports to go away — the wording for the delete
  case is `Cannot delete export <name> as it is in use by <stack>` — so the update
  fails and rolls back. One installed with `HostValueSource=ssm` reads the host's
  Parameter Store values instead, which the update deletes without any refusal:
  the extension keeps running on the values it resolved, and its next update fails
  because they are gone. See
  [host values](feature-platform-developer-guide.md#2-implement-the-host-contract).
- **Extension stacks own their own data, and deleting them destroys it.** Their
  DynamoDB tables and buckets are part of the extension stack, so a `delete-stack`
  takes any configuration and history the extension stored with it. Export
  anything you need first.
- **The `InstalledFeatures` table is retained, not deleted, and the platform does
  not reuse it.** It carries `DeletionPolicy: Retain`, as does the extension
  Terraform runner's state bucket (`ExtensionTerraformStateBucket`) when the runner
  is enabled, so turning the platform off leaves both in the account, encrypted with
  the stack's key. Turning the platform back on creates a new, empty table, so
  extensions have to be re-installed. Delete the old table and bucket yourself once
  you no longer need them.

### Tear-down

```bash
idp-cli delete
```

Two feature-platform resources are retained when the stack is deleted: the
`InstalledFeaturesTable` DynamoDB table and, when the extension Terraform runner is
enabled, its `ExtensionTerraformStateBucket`, which keeps the runner's state so that
deleting the host does not orphan the extensions it installed. Both carry
`DeletionPolicy: Retain` and are encrypted with the stack's retained KMS key.
`idp-cli delete --force-delete-all` removes them; without it they stay, and `delete`
names them among what still uses the key before it suggests scheduling the key's
deletion. See [The retained KMS key](idp-cli.md#the-retained-kms-key). The platform's
other resources are deleted with the stack. Any feature stacks the admin launched separately must be deleted by
the admin (they live in the same account but are outside the main stack's
dependency graph). Delete them first: an extension installed with
`HostValueSource=ssm` holds no import of the main stack's exports, so nothing
stops the main stack's deletion while it is installed, and it is left pointing at
resources that no longer exist.

## Authoring a feature

> **Full walkthrough:** the [Feature Platform Developer Guide](feature-platform-developer-guide.md)
> covers the whole lifecycle for both OSS and Marketplace extensions — scaffold,
> host contract, adding to the catalog, publishing, and local testing. The
> summary below is the quick version.

Scaffold a new feature project from the bundled template with one CLI command:

```bash
pip install -e lib/idp_common_pkg -e lib/idp_sdk -e lib/idp_feature_sdk
idp-feature-cli init ./my-feature \
    --feature-id my-feature \
    --display-name "My Feature"
```

This copies `feature-platform/feature-template/` into `./my-feature` and
substitutes the placeholder featureId / displayName / version literals
throughout (`feature.yaml`, `template.yaml`, `entry.tsx`, `App.tsx`,
`package.json`, `handler.py`, `README.md`), giving you a working feature you can
iterate on. Then:

```bash
idp-feature-cli validate ./my-feature       # validate against the manifest schema
idp-feature-cli build ./my-feature           # build CFN + Lambda + UMD UI bundle
idp-feature-cli publish ./my-feature \        # upload artifacts + print Launch Stack URL
    --bucket-basename <your-feature-bucket> \   # region appended automatically (matches `idp-cli publish`)
    --region us-east-1
```

Once published, the new feature appears in the IDP nav automatically (the UI
fetches the catalog via `listCatalogFeatures` — no main-stack rebuild needed).
Set `showInNav: false` in `feature.yaml` to keep it off the nav until
installed (discoverable via **Extensions → Browse catalog** instead), as the
bundled reference samples do.

The host contract a feature must satisfy:

- **UI bundle** — a UMD module that calls
  `window.IdpFeatures.register(featureId, { Component, version, displayName })`
  and resolves React / ReactDOM / Cloudscape / aws-amplify / react-router-dom
  from `window.*` externals (so it shares the host's React instance — see
  `src/ui/src/components/feature-page/feature-host-globals.ts`).
- **CFN template** — registers itself via the `registerFeature` mutation from a
  custom resource on create, and uploads its UI bundle into
  `WebUIBucket/features/<id>/v<ver>/`.
- **`feature.yaml` manifest** — validated against
  `lib/idp_feature_sdk/idp_feature_sdk/schemas/feature-manifest.schema.json`.

## Cost

In the default (auto-subscribe) mode:

- Extra cost: pennies/month (DDB on-demand + feature-platform Lambdas at idle +
  S3 feature bucket).
- Extra resources: S3 feature bucket, DDB `InstalledFeatures` table,
  feature-platform Lambdas + log groups + IAM roles, the pipeline-hooks
  dispatcher Lambda.
- No EC2.

With `EnableFeaturePlatform=false`, none of the above are created.
