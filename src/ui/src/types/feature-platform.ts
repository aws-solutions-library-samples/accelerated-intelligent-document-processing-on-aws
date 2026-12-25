// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * TypeScript mirror of the feature-platform GraphQL types
 * (see the `Feature Platform (optional)` blocks in nested/api-resolvers/src/api/schema.graphql).
 *
 * Codegen also emits these types into src/ui/src/graphql/generated/schema-types.ts.
 * This file keeps hand-written copies of the subset the feature platform UI
 * uses, so that code compiles without a codegen run, and it holds UI-only
 * types the schema has no equivalent for (such as the `Locale` fields).
 */

import type { Locale } from '../i18n/locales';

export type FeatureEntitlementState = 'NONE' | 'ACTIVE' | 'EXPIRED';

/** "oss" = open-source bundled feature (install directly); "marketplace" =
 * closed-source extension requiring an AWS Marketplace subscription. */
export type CatalogFeatureSource = 'oss' | 'marketplace';

/** A catalog feature's name and description in one other language. */
export interface CatalogFeatureTranslation {
  /** Language tag, such as `fr-CA` or `ko`. */
  locale: string;
  /** Null when this language translates only the description. */
  displayName: string | null;
  /** Null when this language translates only the name. */
  description: string | null;
}

/**
 * A feature listed in the catalog manifest (catalog.json), whether or not this
 * IDP stack has it installed. Drives the nav section's catalog entries and the
 * FeaturePage Install / Subscribe CTA.
 */
export interface CatalogFeature {
  featureId: string;
  displayName: string;
  latestVersion: string;
  iconUrl: string | null;
  /** Short description shown on nav hover and the not-yet-installed page. */
  description: string | null;
  /**
   * The name and description in other languages, one item per language tag (catalog
   * schema 1.2). Null, empty or absent from an older host or catalog, which shows the
   * English. `useCatalogFeatures` applies the one for the UI's language to
   * `displayName` and `description`.
   */
  translations?: CatalogFeatureTranslation[] | null;
  /**
   * Set by `useCatalogFeatures`, never by the API: true when `displayName` is a
   * translation, so it is preferred over the English name an installed extension
   * registered (`extensionDisplayName`).
   */
  localizedDisplayName?: boolean;
  /** "Learn more" link. OSS: a docs-site slug (e.g. "extensions/sample-document-status")
   * or absolute URL. Empty for marketplace (falls back to marketplaceListingUrl). */
  docsUrl: string | null;
  /** Whether the feature gets its own Extensions nav entry before it's installed
   * (installed features always appear). Null/absent means true; false for
   * reference samples, discoverable via Browse catalog only. */
  showInNav: boolean | null;
  /** "oss" or "marketplace"; defaults to "oss" when absent. */
  source: CatalogFeatureSource | null;
  /** Marketplace-only: product code GetEntitlements is queried against. */
  productCode: string | null;
  /** Marketplace-only: public listing page the Subscribe CTA links to. */
  marketplaceListingUrl: string | null;
  /**
   * Whether this feature can be installed in the host stack's own region.
   * Marketplace extensions are region-scoped: `sam package` bakes an absolute,
   * region-specific s3:// CodeUri into the published template, and a Lambda's
   * code bucket must live in the function's region. When false, show where it
   * IS available instead of a Subscribe button that dead-ends.
   * Always true for OSS features; null/absent from an older host → treat as true.
   */
  availableInRegion: boolean | null;
  /**
   * Regions this feature publishes artifacts to. Empty for OSS features (they
   * ship with the host, so they aren't region-scoped).
   */
  availableRegions: string[] | null;
  /**
   * How this host installs the extension: `cloudformation` (a stack, through the
   * CloudFormation console) or `terraform` (a Terraform module). Used only to label
   * the Install and Update actions; the action itself follows `getFeatureLaunchUrl`.
   * Null or absent from an older host, which installs with CloudFormation.
   */
  installTool?: FeatureDeploymentTool | null;
  /**
   * On a Terraform host: why this release cannot be installed there (it publishes
   * no Terraform module, because it reads the host's CloudFormation exports). The
   * page then offers no install. Null elsewhere, and from an older host.
   */
  terraformUnavailable?: string | null;
}

export interface InstalledFeature {
  featureId: string;
  displayName: string;
  installedVersion: string;
  /** Populated from the feature bucket's latest.json; null if unknown. */
  latestVersion: string | null;
  updateAvailable: boolean;
  stackName: string;
  stackRegion: string;
  stackId: string | null;
  uiBundlePath: string;
  featureApiEndpoint: string | null;
  iconUrl: string | null;
  installedAt: string;
  installedBy: string | null;
  /**
   * The tool that deployed the extension, from its registration: `cloudformation`
   * (a stack) or `terraform` (a module on a Terraform host). Null or absent for a
   * registration written before the field existed, which is a CloudFormation stack.
   */
  deployer?: FeatureDeploymentTool | null;
  /**
   * Names of the host values the extension reads (`UserPoolId`, ...). Null for an
   * extension that did not say (published before 0.7.0). Optional because a mocked
   * or older response may omit it.
   */
  hostValues?: string[] | null;
  /**
   * How it reads them: `ssm` (Parameter Store, resolved when its stack is deployed,
   * so a host update reaches it only when the extension is applied again) or
   * `exports`. Null when the extension does not declare it.
   */
  hostValueSource?: string | null;
}

/** The tool a host, or one of its extensions, is deployed with. */
export type FeatureDeploymentTool = 'cloudformation' | 'terraform';

/**
 * Which authority must confirm an extension's subscription. Declared per
 * extension — in the host catalog and in the extension's own template — so one
 * stack can confirm a listed product against real AWS Marketplace while checking
 * in-development extensions against a simulator.
 *
 * Same three words as the `source` vocabulary, deliberately, so the host and the
 * extension speak one language. Note `none` here means "check nothing", which is
 * not what the `none` *source* means ("no product code registered").
 */
export type FeatureLicenseMode = 'none' | 'simulated' | 'marketplace-live';

export interface FeatureEntitlement {
  featureId: string;
  state: FeatureEntitlementState;
  expiresAt: string | null;
  customerIdentifier: string | null;
  productCode: string | null;
  /**
   * Which mechanism produced this state:
   * - `marketplace` — GetEntitlements via a configured endpoint (simulator or override)
   * - `simulator` — the local marketplace-simulator
   * - `marketplace-live` — the real buyer-side AWS Marketplace Agreement API
   * - `advisory` — the live check was UNREACHABLE, so ACTIVE was assumed rather
   *   than locking a possibly-paying customer out. Not a confirmed subscription.
   * - `auto` — entitlement checks disabled; everything treated as subscribed
   * - `oss` / `none` — open-source feature, or no product code registered
   */
  source: 'marketplace-live' | 'simulated' | 'advisory' | 'auto' | 'oss' | 'none';
  /**
   * Which AUTHORITY the host checked this extension against — per-extension, not
   * per-stack. `source` says what the answer was and whether it can be trusted;
   * this says who was asked.
   */
  licenseMode?: FeatureLicenseMode | null;
  /** What the installed extension declares it enforces. Null before install. */
  declaredLicenseMode?: FeatureLicenseMode | null;
  /** What the host catalog declares it should check. */
  catalogLicenseMode?: FeatureLicenseMode | null;
  /**
   * The two disagree. The host uses the extension's value and explains rather
   * than blocking — a second gate that can disagree with the extension's own is
   * the original problem in mirror image.
   */
  licenseModeMismatch?: boolean | null;
  /**
   * URL the UI must redirect the admin to (new tab) in order to accept
   * pricing, EULA, and the AWS Customer Agreement. Populated only by the
   * `subscribeFeature` mutation; null on `checkFeatureEntitlement`.
   */
  marketplaceUrl?: string | null;
}

export interface FeatureLaunchUrl {
  featureId: string;
  version: string;
  launchUrl: string;
  templateUrl: string;
  stackName: string;
  /** JSON-encoded parameters map. */
  parameters: string;
  /**
   * The tool the host is deployed with. On a Terraform host `launchUrl` is empty and
   * must not be opened: the extension is installed through
   * `getExtensionTerraformConfiguration` instead. Null or absent from an older host,
   * which is a CloudFormation host.
   */
  deploymentTool?: FeatureDeploymentTool | null;
  /** True on a Terraform host whose extension Terraform runner is on. */
  terraformRunnerEnabled?: boolean | null;
  /** On a Terraform host: why this release cannot be installed there, or null. */
  terraformUnavailable?: string | null;
  /**
   * The `idp-feature-cli deploy` command that installs or updates the extension,
   * with every value given. Null from an older host.
   */
  cliCommand?: string | null;
}

/** What an extension Terraform configuration or run does to the extension. */
export type ExtensionTerraformAction = 'install' | 'update' | 'uninstall';

/** The state of one run of the extension Terraform runner. */
export type ExtensionTerraformRunStatus = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED';

/** One file of an extension's Terraform root configuration. */
export interface ExtensionTerraformFile {
  name: string;
  content: string;
}

/**
 * One run of the extension Terraform runner (an ECS task in the host's account),
 * as `startExtensionTerraformRun` and `getExtensionTerraformRun` return it.
 */
export interface ExtensionTerraformRun {
  featureId: string;
  runId: string;
  action: ExtensionTerraformAction | string;
  status: ExtensionTerraformRunStatus | string;
  version: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  startedBy: string | null;
  message: string | null;
  /** The page of log lines after the `logToken` the call was given. */
  logLines: string[] | null;
  /** The token that reads the next page of the log. */
  nextLogToken: string | null;
}

/**
 * The Terraform root configuration and commands for one extension action on a
 * Terraform host (`getExtensionTerraformConfiguration`). Nothing is applied by
 * reading it.
 */
export interface ExtensionTerraformConfiguration {
  featureId: string;
  action: ExtensionTerraformAction | string;
  deploymentTool: FeatureDeploymentTool | string;
  runnerEnabled: boolean;
  version: string | null;
  stackName: string;
  moduleUrl: string | null;
  moduleSha256: string | null;
  files: ExtensionTerraformFile[];
  commands: string;
  backendNote: string;
  cliCommand: string;
  /** A run for this extension that has not finished, if there is one. */
  activeRun: ExtensionTerraformRun | null;
}

/**
 * Contract the feature's UMD bundle must implement when it is loaded into the
 * host. The bundle calls `window.IdpFeatures.register(featureId, registration)`
 * exactly once at script-load time.
 */
export interface FeatureRegistration {
  /** The React component to render inside <FeaturePage>. Receives FeatureContext as a prop. */
  Component: React.ComponentType<FeatureContext>;
  /** The feature's declared version (should match installedVersion). */
  version: string;
  /** Human-readable display name (should match the registered row). */
  displayName: string;
  /**
   * Optional entries for the host's side navigation. When present and non-empty,
   * the host shows a section titled with the feature's display name, first in the
   * navigation and expanded, whose links open `/features/<featureId>/<subPath>`.
   * The host reads it once the bundle has registered, so it appears after the
   * feature's page has been opened in the session; the stack's landing feature
   * (`DefaultFeatureId`) is loaded by the navigation itself, so its section is
   * there from sign-in. Navigation only: it grants nothing.
   */
  nav?: FeatureNavItem[];
}

/**
 * One entry of `FeatureRegistration.nav`.
 */
export interface FeatureNavItem {
  /** Link text, shown as given (the extension translates it, if it wants to). */
  label: string;
  /**
   * Where the link goes, below `/features/<featureId>/`: `''` is the feature's
   * root, `'claims'` opens `#/features/<featureId>/claims`. Leading and trailing
   * slashes are ignored. The link is highlighted while the current sub-path is
   * this one or below it, the longest match winning.
   */
  subPath: string;
  /**
   * A Cloudscape icon name (`'folder'`, `'search'`, ...). The side navigation has
   * no leading-icon slot, so the host shows it after the label.
   */
  icon?: string;
}

/**
 * Props passed to the feature's Component. The host hands the feature
 * everything it needs to call its own API and render with the host's theme.
 */
export interface FeatureContext {
  featureId: string;
  installedVersion: string;
  /** If null, the feature has no backend API (pure client-side feature). */
  featureApiEndpoint: string | null;
  /** Fetches a fresh Cognito JWT to authorize feature-API calls. */
  getAuthToken: () => Promise<string>;
  /** Host stack name (same as main IDP stack name). */
  mainStackName: string;
  /**
   * Whether the host is presenting this feature as interactive right now: true
   * when its entitlement state is ACTIVE, false when EXPIRED (the host also
   * wraps the feature in a dimmed overlay in that case, but passes the flag
   * through so a feature can render its own read-only fallback).
   *
   * **Presentation only — never authorization.** This was previously named
   * `subscriptionActive`, which invited exactly the wrong reading: it is a
   * boolean computed by the host and handed to code running in the end user's
   * browser, inside the customer's own AWS account. It reads `true` whenever the
   * host is in `auto` mode, whenever a marketplace simulator is configured, and
   * whenever the live check was unreachable (`advisory`) — all admin-controlled.
   * A paid extension that treats this as its licence check has no licence check.
   * See `entitlementVerified` / `entitlementSource`, and
   * docs/feature-platform-developer-guide.md → "Entitlement enforcement is the
   * extension's job".
   */
  uiAccessAllowed: boolean;
  /**
   * How the host arrived at that state, passed through verbatim so an extension
   * can tell a *verified* subscription from an assumed one. `auto` and
   * `advisory` mean nothing was verified.
   */
  entitlementSource: FeatureEntitlement['source'];
  /**
   * True only when the host actually confirmed an entitlement against a
   * Marketplace API — i.e. ACTIVE from a real check, not `auto`/`advisory`.
   *
   * Still not a licence gate (it is host-computed and browser-delivered), but
   * unlike `uiAccessAllowed` it does not silently read `true` when checks are
   * disabled. Use it to decide whether to *nag*, never to decide whether to
   * *serve*: enforcement belongs in your own backend, against your own
   * seller-side check.
   */
  entitlementVerified: boolean;
  /**
   * The web UI's language: one of the enabled locales (`en`, `fr-CA`, `ko`; `en-XA` on
   * pseudo-locale builds), exactly as `LocaleProvider` resolved it,
   * never a raw stored or browser value. A language switch re-renders the feature's
   * component with the new value; it does not remount it. Extensions declare it
   * optional (`locale?: string`): hosts older than this field do not pass it.
   */
  locale: Locale;
  /**
   * The part of the URL below `/features/<featureId>/`, without a leading or
   * trailing slash: `''` at the feature's root, `'claims/1234'` at
   * `#/features/<featureId>/claims/1234`. It excludes the query string. A change
   * of sub-path re-renders the feature's component with the new value; it does
   * not remount it. Extensions declare it optional: older hosts do not pass it.
   */
  subPath: string;
  /**
   * Moves the browser to `/features/<featureId>/<subPath>`, which is a URL a user
   * can bookmark and the host routes straight back to this feature. `''` is the
   * feature's root. The value is used as given, so encode each path segment you
   * build from data (`encodeURIComponent(caseId)`); a query string is allowed.
   * `replace: true` replaces the current history entry instead of adding one.
   */
  navigate: (subPath: string, options?: { replace?: boolean }) => void;
  /**
   * Supplies the content of the host's right-hand tools (help) panel while this
   * feature's page is shown, in place of the host's Extensions panel. Pass `null`
   * to give the panel back to the host. The host clears it when the feature's page
   * unmounts or the user moves to another feature. Call it from an effect or an
   * event handler, never during render; to change the content, call it again.
   */
  setToolsContent: (content: React.ReactNode | null) => void;
  /** Opens the host's tools panel, showing whatever `setToolsContent` last supplied. */
  openTools: () => void;
}

/**
 * The part of FeatureContext that FeaturePage builds. FeatureLoader adds the
 * tools-panel functions, because it is the component whose lifetime bounds the
 * feature's ownership of the panel.
 */
export type FeatureHostContext = Omit<FeatureContext, 'setToolsContent' | 'openTools'>;

declare global {
  interface Window {
    IdpFeatures?: {
      /** Set by the host before any feature script is loaded. */
      register: (featureId: string, registration: FeatureRegistration) => void;
      /** Set by the host so features can log using the host's logger. */
      log?: (level: 'info' | 'warn' | 'error', message: string, meta?: unknown) => void;
    };
  }
}
