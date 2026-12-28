// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Types for the feature platform UI.
 *
 * The API shapes (catalog features, installed features, entitlements, launch URLs
 * and the extension Terraform configuration and runs) are derived from the types
 * codegen emits into `graphql/generated/schema-types.ts` from the schema of record,
 * `nested/api-resolvers/src/api/schema.graphql`. Each is a `Pick` of the generated
 * type restricted to the fields the matching operation in `graphql/feature-platform.ts`
 * selects, and the field lists below are what the `Pick`s are built from, so a field
 * the schema drops or renames fails to compile here.
 * `graphql/__tests__/feature-platform-drift.test.ts` checks the other half: each
 * operation is valid against the schema and selects exactly these fields.
 *
 * The schema types these fields as plain `String`, so the API types do too. The
 * string-literal unions below (`FeatureDeploymentTool`, `FeatureLicenseMode`, ...)
 * are the values the UI knows how to present, not a promise about what the server
 * returns: compare against them, and treat any other value as unknown.
 *
 * Everything after the API types (the bundle registration contract and the
 * context the host hands an extension) is UI-only and has no schema equivalent.
 */

import type {
  CatalogFeature as GqlCatalogFeature,
  ExtensionTerraformConfiguration as GqlExtensionTerraformConfiguration,
  ExtensionTerraformFile as GqlExtensionTerraformFile,
  ExtensionTerraformRun as GqlExtensionTerraformRun,
  FeatureEntitlement as GqlFeatureEntitlement,
  FeatureEntitlementState as GqlFeatureEntitlementState,
  FeatureLaunchUrl as GqlFeatureLaunchUrl,
  InstalledFeature as GqlInstalledFeature,
  CatalogFeatureTranslation as GqlCatalogFeatureTranslation,
} from '../graphql/generated/schema-types';
import type { Locale } from '../i18n/locales';

// --- Field lists: what each operation in graphql/feature-platform.ts selects ---

/** `listCatalogFeatures`. */
export const CATALOG_FEATURE_FIELDS = [
  'featureId',
  'displayName',
  'latestVersion',
  'iconUrl',
  'description',
  'translations',
  'docsUrl',
  'showInNav',
  'source',
  'productCode',
  'marketplaceListingUrl',
  'availableInRegion',
  'availableRegions',
  'installTool',
  'terraformUnavailable',
] as const satisfies readonly (keyof GqlCatalogFeature)[];

/** `listInstalledFeatures`. */
export const INSTALLED_FEATURE_FIELDS = [
  'featureId',
  'displayName',
  'installedVersion',
  'latestVersion',
  'updateAvailable',
  'stackName',
  'stackRegion',
  'stackId',
  'uiBundlePath',
  'featureApiEndpoint',
  'iconUrl',
  'installedAt',
  'installedBy',
  'deployer',
  'hostValues',
  'hostValueSource',
] as const satisfies readonly (keyof GqlInstalledFeature)[];

/**
 * `checkFeatureEntitlement`, `subscribeFeature` and `unsubscribeFeature` together.
 * Each selects a subset; the fields only some of them select are nullable in the
 * schema, and so optional in the type.
 */
export const FEATURE_ENTITLEMENT_FIELDS = [
  'featureId',
  'state',
  'expiresAt',
  'customerIdentifier',
  'productCode',
  'source',
  'licenseMode',
  'declaredLicenseMode',
  'catalogLicenseMode',
  'licenseModeMismatch',
  'marketplaceUrl',
] as const satisfies readonly (keyof GqlFeatureEntitlement)[];

/** `getFeatureLaunchUrl`. */
export const FEATURE_LAUNCH_URL_FIELDS = [
  'featureId',
  'version',
  'launchUrl',
  'templateUrl',
  'stackName',
  'parameters',
  'deploymentTool',
  'terraformRunnerEnabled',
  'terraformUnavailable',
  'cliCommand',
] as const satisfies readonly (keyof GqlFeatureLaunchUrl)[];

/** `getExtensionTerraformConfiguration`. */
export const EXTENSION_TERRAFORM_CONFIGURATION_FIELDS = [
  'featureId',
  'action',
  'deploymentTool',
  'runnerEnabled',
  'version',
  'stackName',
  'moduleUrl',
  'moduleSha256',
  'files',
  'commands',
  'backendNote',
  'cliCommand',
  'activeRun',
] as const satisfies readonly (keyof GqlExtensionTerraformConfiguration)[];

/** `startExtensionTerraformRun`, `getExtensionTerraformRun`, and `activeRun` above. */
export const EXTENSION_TERRAFORM_RUN_FIELDS = [
  'featureId',
  'runId',
  'action',
  'status',
  'version',
  'startedAt',
  'finishedAt',
  'startedBy',
  'message',
  'logLines',
  'nextLogToken',
] as const satisfies readonly (keyof GqlExtensionTerraformRun)[];

// --- Vocabulary: the values the UI knows how to present ---

/** The tool a host, or one of its extensions, is deployed with. */
export type FeatureDeploymentTool = 'cloudformation' | 'terraform';

/** "oss" = open-source bundled feature (install directly); "marketplace" =
 * closed-source extension requiring an AWS Marketplace subscription. */
export type CatalogFeatureSource = 'oss' | 'marketplace';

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

/**
 * How the host arrived at an entitlement verdict (`FeatureEntitlement.source`):
 * - `marketplace-live` — the real buyer-side AWS Marketplace Agreement API
 * - `simulated` — a marketplace simulator or a configured GetEntitlements endpoint
 * - `advisory` — the live check was UNREACHABLE, so ACTIVE was assumed rather
 *   than locking a possibly-paying customer out. Not a confirmed subscription.
 * - `auto` — entitlement checks disabled; everything treated as subscribed
 * - `oss` / `none` — open-source feature, or no product code registered
 *
 * Only `marketplace-live` is a real subscription check.
 */
export type FeatureEntitlementSource = 'marketplace-live' | 'simulated' | 'advisory' | 'auto' | 'oss' | 'none';

/** What an extension Terraform configuration or run does to the extension. */
export type ExtensionTerraformAction = 'install' | 'update' | 'uninstall';

/** The state of one run of the extension Terraform runner. */
export type ExtensionTerraformRunStatus = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED';

// --- Comparators: compare a schema string against the vocabulary ---
// The API fields are plain strings, so `field === 'terraform'` compiles whatever is
// misspelled. These take the vocabulary type, so a misspelled value is a compile error.

type WireString = string | null | undefined;

export const deploymentToolIs = (value: WireString, tool: FeatureDeploymentTool): boolean => value === tool;

export const catalogSourceIs = (value: WireString, source: CatalogFeatureSource): boolean => value === source;

export const licenseModeIs = (value: WireString, mode: FeatureLicenseMode): boolean => value === mode;

export const entitlementSourceIs = (value: WireString, source: FeatureEntitlementSource): boolean => value === source;

export const terraformRunStatusIs = (value: WireString, status: ExtensionTerraformRunStatus): boolean => value === status;

// --- API types ---

export type FeatureEntitlementState = GqlFeatureEntitlementState;

/** A catalog feature's name and description in one other language. */
export type CatalogFeatureTranslation = GqlCatalogFeatureTranslation;

/**
 * A feature listed in the catalog manifest (catalog.json), whether or not this
 * IDP stack has it installed. Drives the nav section's catalog entries and the
 * FeaturePage Install / Subscribe CTA. Field meanings are documented on
 * `type CatalogFeature` in the schema.
 */
export type CatalogFeature = Pick<GqlCatalogFeature, (typeof CATALOG_FEATURE_FIELDS)[number]> & {
  /**
   * Set by `useCatalogFeatures`, never by the API: true when `displayName` is a
   * translation, so it is preferred over the English name an installed extension
   * registered (`extensionDisplayName`).
   */
  localizedDisplayName?: boolean;
};

/** A feature installed in this stack. Field meanings are on `type InstalledFeature` in the schema. */
export type InstalledFeature = Pick<GqlInstalledFeature, (typeof INSTALLED_FEATURE_FIELDS)[number]>;

/**
 * Subscription / entitlement state for a feature. `source` is one of
 * `FeatureEntitlementSource`, and the three license-mode fields are each one of
 * `FeatureLicenseMode`, as far as the UI knows. `marketplaceUrl` is populated only
 * by `subscribeFeature`.
 */
export type FeatureEntitlement = Pick<GqlFeatureEntitlement, (typeof FEATURE_ENTITLEMENT_FIELDS)[number]>;

/**
 * CloudFormation quick-create URL and metadata for installing or updating a
 * feature. `parameters` is a JSON-encoded map. On a Terraform host
 * (`deploymentTool` is `terraform`) `launchUrl` is empty and must not be opened:
 * the extension is installed through `getExtensionTerraformConfiguration` instead.
 */
export type FeatureLaunchUrl = Pick<GqlFeatureLaunchUrl, (typeof FEATURE_LAUNCH_URL_FIELDS)[number]>;

/** One file of an extension's Terraform root configuration. */
export type ExtensionTerraformFile = GqlExtensionTerraformFile;

/**
 * One run of the extension Terraform runner (an ECS task in the host's account),
 * as `startExtensionTerraformRun` and `getExtensionTerraformRun` return it.
 * `logLines` is the page of the log after the `logToken` the call was given, and
 * `nextLogToken` reads the next page.
 */
export type ExtensionTerraformRun = Pick<GqlExtensionTerraformRun, (typeof EXTENSION_TERRAFORM_RUN_FIELDS)[number]>;

/**
 * The Terraform root configuration and commands for one extension action on a
 * Terraform host (`getExtensionTerraformConfiguration`). Nothing is applied by
 * reading it. `activeRun` is a run for this extension that has not finished; it is
 * re-declared so that it follows `EXTENSION_TERRAFORM_RUN_FIELDS` (what the
 * operation selects) rather than the full generated run type.
 */
export type ExtensionTerraformConfiguration = Omit<
  Pick<GqlExtensionTerraformConfiguration, (typeof EXTENSION_TERRAFORM_CONFIGURATION_FIELDS)[number]>,
  'activeRun'
> & { activeRun?: ExtensionTerraformRun | null };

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
   * How the host arrived at that state, so an extension can tell a *verified*
   * subscription from an assumed one. `auto` and `advisory` mean nothing was
   * verified. Always one of the documented sources: a wire value outside them
   * is passed as `none` (`toEntitlementSource`).
   */
  entitlementSource: FeatureEntitlementSource;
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
