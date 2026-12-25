// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * An extension's name and description in the UI's language, from its catalog entry's
 * `translations` (catalog schema 1.2), with the English as the fallback field by field.
 */

import { describe, expect, it } from 'vitest';

import { catalogTranslationFor, extensionDisplayName, localizeCatalogFeature } from './catalog-translations';
import type { CatalogFeature, CatalogFeatureTranslation } from '../../types/feature-platform';

const entry = (translations?: CatalogFeatureTranslation[] | null): CatalogFeature =>
  ({
    featureId: 'idp-data-generator',
    displayName: 'Test Set Generator',
    description: 'Generate labeled synthetic test sets.',
    latestVersion: '0.1.18',
    iconUrl: null,
    docsUrl: null,
    showInNav: true,
    source: 'oss',
    productCode: null,
    marketplaceListingUrl: null,
    availableInRegion: true,
    availableRegions: [],
    translations,
  }) as CatalogFeature;

const FR: CatalogFeatureTranslation = {
  locale: 'fr-CA',
  displayName: 'Générateur de jeux de tests',
  description: 'Générez des jeux de tests synthétiques étiquetés.',
};

describe('localizeCatalogFeature', () => {
  it('shows the French name and description under fr-CA', () => {
    const shown = localizeCatalogFeature(entry([FR]), 'fr-CA');
    expect(shown.displayName).toBe('Générateur de jeux de tests');
    expect(shown.description).toBe('Générez des jeux de tests synthétiques étiquetés.');
    expect(shown.localizedDisplayName).toBe(true);
  });

  it.each(['en', 'en-XA', 'ko'])('shows the English under %s, which has no translation', (locale) => {
    const original = entry([FR]);
    expect(localizeCatalogFeature(original, locale)).toBe(original);
  });

  it.each([
    ['no translations (a catalog before schema 1.2)', undefined],
    ['null translations', null],
    ['an empty list', []],
  ])('shows the English for %s', (_label, translations) => {
    const original = entry(translations);
    expect(localizeCatalogFeature(original, 'fr-CA')).toBe(original);
  });

  it('keeps the English for a field the translation lacks', () => {
    const shown = localizeCatalogFeature(entry([{ locale: 'fr-CA', displayName: null, description: 'Description française.' }]), 'fr-CA');
    expect(shown.displayName).toBe('Test Set Generator');
    expect(shown.description).toBe('Description française.');
    // The name is English, so the name an installed extension registered still wins.
    expect(shown.localizedDisplayName).toBe(false);
  });
});

describe('catalogTranslationFor', () => {
  const fr = { locale: 'fr', displayName: 'fr', description: null };
  const frFR = { locale: 'fr-FR', displayName: 'fr-FR', description: null };
  const frBE = { locale: 'fr-BE', displayName: 'fr-BE', description: null };

  it('prefers the exact tag, then the bare language, then another region of it', () => {
    expect(catalogTranslationFor([frFR, fr, FR], 'fr-CA')?.displayName).toBe(FR.displayName);
    expect(catalogTranslationFor([frFR, fr], 'fr-CA')?.displayName).toBe('fr');
    expect(catalogTranslationFor([frFR, frBE], 'fr-CA')?.displayName).toBe('fr-BE');
  });

  it('matches the tag without regard to case', () => {
    expect(catalogTranslationFor([{ ...FR, locale: 'FR-ca' }], 'fr-CA')?.displayName).toBe(FR.displayName);
  });

  it('skips a translation with neither field', () => {
    expect(catalogTranslationFor([{ locale: 'fr-CA', displayName: null, description: null }, fr], 'fr-CA')?.displayName).toBe('fr');
  });
});

describe('extensionDisplayName', () => {
  const installed = { displayName: 'Test Set Generator (registered)' };

  it('prefers a translated catalog name over the English name the extension registered', () => {
    expect(extensionDisplayName(installed, localizeCatalogFeature(entry([FR]), 'fr-CA'), 'x')).toBe('Générateur de jeux de tests');
  });

  it('keeps the registered name when the catalog name is English', () => {
    expect(extensionDisplayName(installed, localizeCatalogFeature(entry([FR]), 'en'), 'x')).toBe(installed.displayName);
  });

  it('falls back to the catalog name, then the id', () => {
    expect(extensionDisplayName(null, entry(), 'x')).toBe('Test Set Generator');
    expect(extensionDisplayName(undefined, undefined, 'x')).toBe('x');
  });
});
