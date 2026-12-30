// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Model Limits page's counted message at 0, 1 and 2: the English from the extracted
 * catalog, and the French (Canada) from the committed `fr-CA.json`, so the French is the text
 * that ships. French puts 0 and 1 in the `one` form. The warning only shows when an entry was
 * skipped; 0 is here for the French rule, with the row of the one-entry case. Spaces compare as
 * plain spaces, since the French uses no-break ones.
 */
import { createIntl, type IntlShape } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';

type Values = Record<string, string | number>;
type AtZeroOneTwo = readonly [string, string, string];
type Case = readonly [id: string, values: (n: number) => Values, english: AtZeroOneTwo, french: AtZeroOneTwo];

const catalog = en as Record<string, { defaultMessage: string }>;
const frenchMessages = Object.fromEntries(
  Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]),
);
// A missing or broken entry fails the test instead of falling back to English.
const strict = {
  onError: (error: Error) => {
    throw error;
  },
};
const english = createIntl({ locale: 'en', ...strict });
const french = createIntl({ locale: 'fr-CA', messages: frenchMessages, ...strict });

const say = (intl: IntlShape, id: string, values: Values): string =>
  intl.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values).replace(/\s+/g, ' ');

const CASES: readonly Case[] = [
  [
    'modelConfigLimits.layout.skippedInvalid',
    (n) => ({ count: n, rows: n > 1 ? '1, 4' : '4' }),
    [
      'Skipped 0 entries with an invalid regex (rows 4) — fix them before saving.',
      'Skipped 1 entry with an invalid regex (row 4) — fix it before saving.',
      'Skipped 2 entries with an invalid regex (rows 1, 4) — fix them before saving.',
    ],
    [
      '0 entrée ignorée en raison d’une expression régulière non valide (ligne 4) — corrigez-la avant d’enregistrer.',
      '1 entrée ignorée en raison d’une expression régulière non valide (ligne 4) — corrigez-la avant d’enregistrer.',
      '2 entrées ignorées en raison d’une expression régulière non valide (lignes 1, 4) — corrigez-les avant d’enregistrer.',
    ],
  ],
];

describe('counted messages on the Model Limits page, at 0, 1 and 2', () => {
  it.each(CASES)('%s, in English', (id, values, expected) => {
    expect([0, 1, 2].map((n) => say(english, id, values(n)))).toEqual(expected);
  });

  it.each(CASES)('%s, in French (Canada)', (id, values, _english, expected) => {
    expect([0, 1, 2].map((n) => say(french, id, values(n)))).toEqual(expected);
  });
});
