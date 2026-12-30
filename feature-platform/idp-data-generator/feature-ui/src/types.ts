// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/** Props the host passes to a feature's root Component when it mounts the page. */
export interface FeatureContext {
  featureApiEndpoint: string | null;
  getAuthToken: () => Promise<string>;
  uiAccessAllowed: boolean;
  installedVersion: string;
  /**
   * The web UI's language as a BCP 47 tag: the user's choice among the
   * languages the stack offers (`en`, `fr-CA`, `ko`); `en-XA` on pseudo-locale
   * test builds. Absent on hosts older than this field. Treat a tag you have no
   * translation for as English. When the user switches language the host
   * re-renders your component with the new value; it does not remount it.
   */
  locale?: string;
}

declare global {
  interface Window {
    IdpFeatures?: {
      register: (
        featureId: string,
        registration: {
          Component: React.ComponentType<FeatureContext>;
          version: string;
          displayName: string;
        },
      ) => void;
    };
  }
}

export {};
