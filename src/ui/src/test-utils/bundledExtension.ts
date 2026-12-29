// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Helpers for the tests that render a bundled extension's page (feature-platform/<extension>/
 * feature-ui) through the `@feature-platform/` alias: the context the host would pass, and the
 * catalog text the page should show in a language.
 */
import { IntlMessageFormat } from 'intl-messageformat';

import type { FeatureContext } from '../types/feature-platform';
import en from '../i18n/en.json';
import frCA from '../i18n/fr-CA.json';

type Catalog = Record<string, { defaultMessage?: string; message?: string }>;

/** The FeatureContext the host passes, for an installed open-source extension, in French (Canada). */
export const extensionContext = (overrides: Partial<FeatureContext> = {}): FeatureContext => ({
  featureId: 'test-extension',
  installedVersion: '0.1.0',
  featureApiEndpoint: null,
  getAuthToken: async () => 'id-token',
  mainStackName: 'IDP-test',
  uiAccessAllowed: true,
  entitlementSource: 'oss',
  entitlementVerified: false,
  locale: 'fr-CA',
  subPath: '',
  navigate: () => undefined,
  setToolsContent: () => undefined,
  openTools: () => undefined,
  ...overrides,
});

/**
 * A message as the catalog of `locale` words it, with `values`: the fr-CA entry, or the English
 * when the locale is `en`, with its white space as Testing Library compares a page's text (a run
 * of spaces, French no-break spaces included, as one space). Fails the test when fr-CA has no
 * entry, so a page that shows its text from the catalog is told apart from one that shows English.
 */
export function catalogText(locale: 'en' | 'fr-CA', id: string, values: Record<string, string | number> = {}): string {
  const source = locale === 'en' ? (en as Catalog)[id]?.defaultMessage : (frCA as Catalog)[id]?.message;
  if (source === undefined) throw new Error(`${id} has no ${locale} text`);
  // A tag (<b>…</b>) the caller gives no function for is its text, as a page's DOM reads.
  const tags = Object.fromEntries([...source.matchAll(/<([A-Za-z0-9]+)>/g)].map(([, tag]) => [tag, (chunks: string[]) => chunks.join('')]));
  const formatted = new IntlMessageFormat(source, locale).format({ ...tags, ...values });
  return (Array.isArray(formatted) ? formatted.join('') : String(formatted)).replace(/\s+/g, ' ').trim();
}
