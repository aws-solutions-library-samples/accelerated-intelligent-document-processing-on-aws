// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * useCatalogFeatures hands every caller (the side navigation, the catalog browser, the
 * extension page and its help panel) entries whose name and description are in the UI's
 * language where the catalog translates them, and in English otherwise.
 */
import { waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderHookWithIntl } from '../../test-utils/renderWithIntl';

const graphql = vi.hoisted(() => vi.fn());
vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));

import useCatalogFeatures from '../use-catalog-features';
import { LIST_CATALOG_FEATURES } from '../../graphql/feature-platform';

const CATALOG = [
  {
    featureId: 'idp-data-generator',
    displayName: 'Test Set Generator',
    description: 'Generate test sets.',
    showInNav: true,
    source: 'oss',
    translations: [{ locale: 'fr-CA', displayName: 'Générateur de jeux de tests', description: 'Générez des jeux de tests.' }],
  },
  { featureId: 'docs-by-status', displayName: 'Docs', description: 'English only.', showInNav: false, source: 'oss' },
];

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('useCatalogFeatures and the UI language', () => {
  it('asks the API for the translations', () => {
    expect(LIST_CATALOG_FEATURES).toMatch(/translations\s*\{\s*locale\s+displayName\s+description\s*\}/);
  });

  it('shows the French under fr-CA, and the English where there is none', async () => {
    graphql.mockResolvedValue({ data: { listCatalogFeatures: CATALOG } });
    const { result } = renderHookWithIntl(() => useCatalogFeatures(), {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: {},
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    await waitFor(() => expect(result.current.byId('idp-data-generator')?.displayName).toBe('Générateur de jeux de tests'));
    expect(result.current.byId('idp-data-generator')?.description).toBe('Générez des jeux de tests.');
    expect(result.current.byId('docs-by-status')?.displayName).toBe('Docs');
  });

  it('shows the English under en', async () => {
    graphql.mockResolvedValue({ data: { listCatalogFeatures: CATALOG } });
    const { result } = renderHookWithIntl(() => useCatalogFeatures(), { locale: 'en', enabledLocales: ['en', 'fr-CA'] });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.byId('idp-data-generator')?.displayName).toBe('Test Set Generator');
    expect(result.current.byId('idp-data-generator')?.description).toBe('Generate test sets.');
  });
});
