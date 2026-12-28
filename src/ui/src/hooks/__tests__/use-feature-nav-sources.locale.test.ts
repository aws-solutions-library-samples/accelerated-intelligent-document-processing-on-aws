// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * The side-navigation section an installed extension declares with `nav` is titled with
 * its translated catalog name when there is one, and with its registered name otherwise.
 */
import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../components/feature-page/feature-bundle', () => ({
  loadFeatureBundle: vi.fn(() => Promise.resolve()),
  useFeatureRegistrations: () =>
    new Map([['idp-data-generator', { displayName: 'Bundle name', nav: [{ label: 'Generate', subPath: 'generate' }] }]]),
}));

import useFeatureNavSources from '../use-feature-nav-sources';
import { localizeCatalogFeature } from '../../components/feature-page/catalog-translations';
import type { CatalogFeature, InstalledFeature } from '../../types/feature-platform';

const installed = [{ featureId: 'idp-data-generator', displayName: 'Test Set Generator' } as InstalledFeature];
const catalog = {
  featureId: 'idp-data-generator',
  displayName: 'Test Set Generator',
  description: null,
  translations: [{ locale: 'fr-CA', displayName: 'Générateur de jeux de tests', description: null }],
} as unknown as CatalogFeature;

describe('useFeatureNavSources section titles', () => {
  it('uses the translated catalog name', () => {
    const { result } = renderHook(() => useFeatureNavSources(installed, undefined, [localizeCatalogFeature(catalog, 'fr-CA')]));
    expect(result.current.map((s) => s.displayName)).toEqual(['Générateur de jeux de tests']);
  });

  it('keeps the registered name when the catalog name is English or absent', () => {
    expect(
      renderHook(() => useFeatureNavSources(installed, undefined, [localizeCatalogFeature(catalog, 'en')])).result.current[0].displayName,
    ).toBe('Test Set Generator');
    expect(renderHook(() => useFeatureNavSources(installed, undefined)).result.current[0].displayName).toBe('Test Set Generator');
  });
});
