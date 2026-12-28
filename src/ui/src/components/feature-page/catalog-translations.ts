// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * An extension's name and description in the UI's language.
 *
 * The extension catalog and the side navigation list an extension under its catalog
 * entry's `displayName` and `description` before it is installed, so the extension's
 * own bundle cannot translate them. The catalog entry carries them per language tag
 * instead (`translations`, catalog schema 1.2), and `useCatalogFeatures` hands every
 * caller entries whose two fields are already in the UI's language, by `localizeCatalogFeature`.
 *
 * The choice, for UI locale `fr-CA`: the translation tagged `fr-CA`, else `fr`, else
 * another `fr-*` (the first by tag); each field the chosen translation lacks stays
 * English. English locales (`en`, and the `en-XA` pseudo-locale) always show the
 * English. A host older than catalog schema 1.2 returns no translations, so every
 * entry shows the English.
 */

import type { CatalogFeature, CatalogFeatureTranslation, InstalledFeature } from '../../types/feature-platform';

const languageOf = (tag: string): string => tag.split('-')[0].toLowerCase();

/** The translation the UI in `locale` shows, or null when it shows the English. */
export function catalogTranslationFor(
  translations: readonly CatalogFeatureTranslation[] | null | undefined,
  locale: string,
): CatalogFeatureTranslation | null {
  if (!translations?.length || !locale) return null;
  const language = languageOf(locale);
  if (language === 'en') return null;
  const wanted = locale.toLowerCase();
  const usable = translations.filter((t) => t && typeof t.locale === 'string' && (t.displayName || t.description));
  return (
    usable.find((t) => t.locale.toLowerCase() === wanted) ??
    usable.find((t) => t.locale.toLowerCase() === language) ??
    [...usable].sort((a, b) => a.locale.localeCompare(b.locale)).find((t) => languageOf(t.locale) === language) ??
    null
  );
}

/**
 * The entry with `displayName` and `description` in the UI's language, and
 * `localizedDisplayName` true when the name is a translation. Returns the entry
 * itself when nothing is translated for `locale`.
 */
export function localizeCatalogFeature(feature: CatalogFeature, locale: string): CatalogFeature {
  const translation = catalogTranslationFor(feature.translations, locale);
  if (!translation) return feature;
  return {
    ...feature,
    displayName: translation.displayName || feature.displayName,
    description: translation.description || feature.description,
    localizedDisplayName: Boolean(translation.displayName),
  };
}

/**
 * The name to show for an extension: a translated catalog name first, since the
 * name an installed extension registered is its English one; then the registered
 * name, which is what the extension's own stack wrote; then the catalog's English
 * name; then the id.
 */
export function extensionDisplayName(
  installed: Pick<InstalledFeature, 'displayName'> | null | undefined,
  catalog: Pick<CatalogFeature, 'displayName' | 'localizedDisplayName'> | null | undefined,
  featureId: string,
): string {
  if (catalog?.localizedDisplayName && catalog.displayName) return catalog.displayName;
  return installed?.displayName || catalog?.displayName || featureId;
}
