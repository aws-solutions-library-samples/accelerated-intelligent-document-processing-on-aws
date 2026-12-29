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
  uiAccessAllowed: boolean;
  /**
   * The web UI's language as a BCP 47 tag: the user's choice among the
   * languages the stack offers (`en`, `fr-CA`, `ko`); `en-XA` on pseudo-locale
   * test builds. Absent on hosts older than this field. Treat a tag you have no
   * translation for as English. When the user switches language the host
   * re-renders your component with the new value; it does not remount it.
   */
  locale?: string;
}

export interface FeatureRegistration {
  Component: React.ComponentType<FeatureContext>;
  version: string;
  displayName: string;
}

declare global {
  interface Window {
    IdpFeatures?: {
      register: (featureId: string, registration: FeatureRegistration) => void;
    };
  }
}
