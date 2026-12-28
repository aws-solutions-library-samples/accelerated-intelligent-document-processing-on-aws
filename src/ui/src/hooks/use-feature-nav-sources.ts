// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useEffect, useMemo } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';

import type { CatalogFeature, InstalledFeature } from '../types/feature-platform';
import { extensionDisplayName } from '../components/feature-page/catalog-translations';
import { loadFeatureBundle, useFeatureRegistrations } from '../components/feature-page/feature-bundle';
import { normalizeFeatureNav, type FeatureNavSource } from '../components/genaiidp-layout/feature-nav-sections';

const logger = new ConsoleLogger('useFeatureNavSources');

// One attempt per bundle per page load, so a bundle that fails to load is not
// requested again on every page the navigation renders on.
const preloadAttempted = new Set<string>();

/**
 * The installed extensions that declare side-navigation entries, the landing
 * feature (`defaultFeatureId`) first and the rest by display name.
 *
 * An extension's entries are known once its bundle has registered, which happens
 * when its page is first opened. The landing feature's bundle is loaded here as
 * soon as the installed list names it, so its entries are there from sign-in on
 * every page.
 *
 * A section is titled with the extension's catalog name when the catalog translates
 * it for the UI's language (`catalog`, from `useCatalogFeatures`), and otherwise with
 * the name the extension registered.
 */
const useFeatureNavSources = (
  installed: readonly InstalledFeature[],
  defaultFeatureId: string | undefined,
  catalog: readonly CatalogFeature[] = [],
): FeatureNavSource[] => {
  const registrations = useFeatureRegistrations();
  const landing = defaultFeatureId ? installed.find((f) => f.featureId === defaultFeatureId) : undefined;
  const landingBundlePath = landing?.uiBundlePath;

  useEffect(() => {
    if (!defaultFeatureId || !landingBundlePath) return;
    const key = `${defaultFeatureId}|${landingBundlePath}`;
    if (preloadAttempted.has(key)) return;
    preloadAttempted.add(key);
    loadFeatureBundle(defaultFeatureId, landingBundlePath).catch((e) => {
      // The landing page itself reports a bundle that fails to load; the
      // navigation just goes without that feature's section.
      logger.warn(`Landing feature ${defaultFeatureId} bundle did not load for the navigation:`, e);
    });
  }, [defaultFeatureId, landingBundlePath]);

  return useMemo(() => {
    const sources = installed.flatMap((f): FeatureNavSource[] => {
      const registration = registrations.get(f.featureId);
      const nav = normalizeFeatureNav(registration?.nav);
      if (nav.length === 0) return [];
      const registered = f.displayName || registration?.displayName || f.featureId;
      const entry = catalog.find((c) => c.featureId === f.featureId);
      return [{ featureId: f.featureId, displayName: extensionDisplayName({ displayName: registered }, entry, f.featureId), nav }];
    });
    return sources.sort((a, b) => {
      if (a.featureId === defaultFeatureId) return -1;
      if (b.featureId === defaultFeatureId) return 1;
      return a.displayName.toLowerCase().localeCompare(b.displayName.toLowerCase());
    });
  }, [installed, registrations, defaultFeatureId, catalog]);
};

export default useFeatureNavSources;
