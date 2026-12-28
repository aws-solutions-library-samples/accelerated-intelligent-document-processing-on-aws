// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Local mirror of the host's FeatureContext type. Keep this file in sync with
 *   src/ui/src/types/feature-platform.ts (in the main IDP UI).
 * The host passes an object matching this shape to the feature's Component
 * as its sole prop.
 */
export interface FeatureContext {
  featureId: string;
  installedVersion: string;
  featureApiEndpoint: string | null;
  getAuthToken: () => Promise<string>;
  mainStackName: string;
  /**
   * UX affordance ONLY — not a licence gate.
   *
   * A host-computed boolean delivered to code running in the end user's browser,
   * in the customer's own AWS account. It is `true` whenever the host is in
   * `auto` mode, whenever a marketplace simulator is configured, and whenever
   * the live subscription check was unreachable (`advisory`) — all of which an
   * account admin controls. Use it to disable buttons and render read-only
   * fallbacks; never to decide whether to serve paid functionality.
   */
  uiAccessAllowed: boolean;
  /**
   * How the host arrived at that state. `auto` / `advisory` / `simulated` all
   * mean nothing was verified. `marketplace-live` means the buyer-side
   * Agreement API answered **against real AWS** — the host derives it from
   * whether a Marketplace endpoint override is in effect, not from its
   * SubscriptionMode parameter, so a simulator-backed check reports
   * `simulated` and cannot forge this value.
   */
  entitlementSource?: 'marketplace-live' | 'simulated' | 'advisory' | 'auto' | 'oss' | 'none';
  /**
   * True only when the host actually confirmed an entitlement against real
   * AWS Marketplace. Unlike `uiAccessAllowed` it does not read `true` when
   * checks are disabled, unreachable, or simulator-backed — but it is still host-computed and
   * browser-delivered, so it is a signal to *warn* on, not to gate on.
   *
   * If you are building a PAID extension: enforce in your own backend against
   * your own seller-side check. See
   * docs/feature-platform-developer-guide.md -> "Entitlement enforcement is the
   * extension's job".
   */
  entitlementVerified?: boolean;
  /**
   * The web UI's language as a BCP 47 tag: the user's choice among the
   * languages the stack offers (`en`, `fr-CA`, `ko`); `en-XA` on pseudo-locale
   * test builds. Absent on hosts older than this field. Treat a tag you have no
   * translation for as English. When the user switches language the host
   * re-renders your component with the new value; it does not remount it.
   */
  locale?: string;
  /**
   * The part of the URL below `/features/<featureId>/`, without a leading or
   * trailing slash: `''` at your root, `'claims/1234'` at
   * `#/features/<featureId>/claims/1234`. Excludes the query string. A change
   * re-renders your component; it does not remount it. Absent on older hosts.
   */
  subPath?: string;
  /**
   * Moves to `/features/<featureId>/<subPath>`, a URL the user can bookmark.
   * `''` is your root. The value is used as given: encode each segment built
   * from data with `encodeURIComponent`. Absent on older hosts.
   */
  navigate?: (subPath: string, options?: { replace?: boolean }) => void;
  /**
   * Supplies the host's right-hand tools (help) panel while your page is shown,
   * in place of the host's Extensions panel; `null` gives it back. The host
   * clears it when your page unmounts. Call it from an effect or an event
   * handler, never during render. Absent on older hosts.
   */
  setToolsContent?: (content: React.ReactNode | null) => void;
  /** Opens the host's tools panel. Absent on older hosts. */
  openTools?: () => void;
}

/** One entry of the host's side navigation for this extension. */
export interface FeatureNavItem {
  /** Link text, shown as given. */
  label: string;
  /** Below `/features/<featureId>/`: `''` is your root, `'cases'` opens `#/features/<featureId>/cases`. */
  subPath: string;
  /** A Cloudscape icon name, shown after the label. */
  icon?: string;
}

export interface FeatureRegistration {
  Component: React.ComponentType<FeatureContext>;
  version: string;
  displayName: string;
  /**
   * Optional side-navigation entries: the host shows a section titled with your
   * display name, first and expanded, linking to these sub-paths. Older hosts
   * ignore it.
   */
  nav?: FeatureNavItem[];
}

declare global {
  interface Window {
    IdpFeatures?: {
      register: (featureId: string, registration: FeatureRegistration) => void;
    };
  }
}
