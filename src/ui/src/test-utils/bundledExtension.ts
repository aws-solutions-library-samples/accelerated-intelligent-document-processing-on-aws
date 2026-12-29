// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Helpers for the tests that render a bundled extension's page (feature-platform/<extension>/
 * feature-ui) through the `@feature-platform/` alias: the context the host would pass, and the
 * catalog text the page should show in a language.
 */
import { IntlMessageFormat } from 'intl-messageformat';
import type { ReactNode } from 'react';

import type { FeatureContext } from '../types/feature-platform';
import { MARK_CLOSE, MARK_OPEN } from './markedCatalog';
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

/** The formatter an extension page words its text with (its `i18n.generated.ts`'s `Text`). */
interface ExtensionText {
  t(...args: unknown[]): string;
  rich(message: unknown, values: Record<string, unknown>): ReactNode[];
  number(...args: unknown[]): string;
  fixed(...args: unknown[]): string;
  date(...args: unknown[]): string;
}

const mark = (text: string): string => `${MARK_OPEN}${text}${MARK_CLOSE}`;
const markParts = (parts: ReactNode[]): ReactNode[] => parts.map((part) => (typeof part === 'string' ? mark(part) : part));
const unmark = (value: unknown): unknown =>
  typeof value === 'string' ? value.split(MARK_OPEN).join('').split(MARK_CLOSE).join('') : value;

/**
 * A message's values unmarked: a number, date or message the page worded arrives marked, and the
 * message that takes it is marked whole, so a render never holds a mark inside a mark (which
 * `textOutsideCatalog`, taking out the innermost runs, would report).
 */
const unmarkValues = (values: Record<string, unknown> | undefined) =>
  values && Object.fromEntries(Object.entries(values).map(([name, value]) => [name, unmark(value)]));

/**
 * The same formatter, with everything it words marked ⟦ ⟧ as `markedCatalog()` marks the UI's
 * messages: its messages, the text inside their tags, and its numbers and dates. A test mocks
 * the extension's `i18n.generated` module so that `createText` returns this, renders the page,
 * and expects `textOutsideCatalog(container, { allowed })` to list nothing but its fixture data
 * and Cloudscape's own text: anything else is text the page wrote itself.
 */
export function markText<T extends ExtensionText>(text: T): T {
  return {
    ...text,
    t: (message: unknown, values?: Record<string, unknown>) => mark(text.t(message, unmarkValues(values))),
    rich: (message: unknown, values: Record<string, unknown>) =>
      markParts(
        text.rich(
          message,
          Object.fromEntries(
            Object.entries(values).map(([name, value]) => [
              name,
              typeof value === 'function'
                ? (chunks: ReactNode[], key: string) => (value as (c: ReactNode[], k: string) => ReactNode)(markParts(chunks), key)
                : unmark(value),
            ]),
          ),
        ),
      ),
    number: (...args: unknown[]) => mark(text.number(...args)),
    fixed: (...args: unknown[]) => mark(text.fixed(...args)),
    date: (...args: unknown[]) => mark(text.date(...args)),
  };
}
