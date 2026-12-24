// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Server-written Inbox messages in the reader's language. The fixture is what the server's
 * notices send today (idp_common's test_server_message_keys.py asserts that): each entry's
 * message key, its arguments, and the English title and body stored beside them. In English
 * the UI's wording of every entry is exactly the stored English; in French (Canada) and
 * Korean every entry reads from the catalog, with its arguments in place. A message stored
 * without a key, with a key this build does not know, or with arguments that do not fit, is
 * shown as stored.
 */
import { createIntl, type IntlShape } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import ko from '../../../i18n/ko.json';
import { localizeInboxMessage, SERVER_MESSAGES } from '../server-messages';
import fixture from './server-messages.fixture.json';

type Entry = { messageKey: string; messageArgs: Record<string, string | number>; title: string; body: string };
const entries = fixture as unknown as Entry[];

const catalog = (raw: Record<string, { message?: string } | string>): Record<string, string> =>
  Object.fromEntries(Object.entries(raw).map(([id, v]) => [id, typeof v === 'string' ? v : (v.message ?? '')]));

const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {} });
const intlFor = (locale: string, raw: Record<string, { message?: string } | string>): IntlShape =>
  createIntl({
    locale,
    defaultLocale: 'en',
    messages: catalog(raw),
    onError: (e) => {
      throw e;
    },
  });

const stored = (e: Entry, overrides: Partial<{ messageKey: string | null; messageArgs: unknown }> = {}) => ({
  title: e.title,
  body: e.body,
  messageKey: e.messageKey,
  messageArgs: JSON.stringify(e.messageArgs),
  ...overrides,
});

describe('server messages', () => {
  it('word every key the server sends', () => {
    expect(new Set(entries.map((e) => e.messageKey))).toEqual(new Set(Object.keys(SERVER_MESSAGES)));
  });

  it.each(entries.map((e) => [e.messageKey, e] as const))('read in English as the server stored %s', (_key, e) => {
    const shown = localizeInboxMessage(stored(e), english);
    expect({ title: shown.title, body: shown.body }).toEqual({ title: e.title, body: e.body });
  });

  it.each([
    ['fr-CA', frCA],
    ['ko', ko],
  ] as const)('read in %s from its catalog, arguments in place', (locale, raw) => {
    const intl = intlFor(locale, raw as Record<string, { message?: string }>);
    for (const e of entries) {
      const shown = localizeInboxMessage(stored(e), intl);
      expect(shown.body, e.messageKey).not.toEqual(e.body);
      for (const value of Object.values(e.messageArgs)) {
        if (typeof value === 'string') expect(`${shown.title} ${shown.body}`, e.messageKey).toContain(value);
      }
    }
  });

  it('shows a message without a usable key as stored', () => {
    const e = entries.find((x) => x.messageKey === 'review.itemReassigned')!;
    const french = intlFor('fr-CA', frCA as Record<string, { message?: string }>);
    for (const overrides of [
      { messageKey: null },
      { messageKey: 'review.somethingNewer' },
      { messageKey: 'toString' },
      { messageKey: 'constructor' },
      { messageArgs: null },
      { messageArgs: '{not json' },
      { messageArgs: JSON.stringify({ item: 'x.pdf' }) },
      { messageArgs: JSON.stringify({ item: 7, queue: 'q' }) },
    ]) {
      const shown = localizeInboxMessage(stored(e, overrides), french);
      expect({ title: shown.title, body: shown.body }).toEqual({ title: e.title, body: e.body });
    }
  });

  it('accepts arguments already parsed', () => {
    const e = entries.find((x) => x.messageKey === 'review.claimExpired')!;
    const french = intlFor('fr-CA', frCA as Record<string, { message?: string }>);
    expect(localizeInboxMessage(stored(e, { messageArgs: e.messageArgs }), french).title).toContain('invoice 7.pdf');
  });
});
