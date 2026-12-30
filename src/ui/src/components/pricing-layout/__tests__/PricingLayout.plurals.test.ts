// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Pricing page's counted message at 0, 1 and 2: the English from the extracted catalog,
 * and the French (Canada) from the committed `fr-CA.json`, so the French is the text that
 * ships. French puts 0 and 1 in the `one` form. The error only shows when a price is invalid;
 * 0 is here for the French rule. Spaces compare as plain spaces, since the French uses no-break
 * ones.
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
    'pricing.layout.cannotSaveInvalidPrices',
    (n) => ({ count: n }),
    [
      'Cannot save: 0 prices are not valid. Correct the prices listed under Invalid prices and save again.',
      'Cannot save: 1 price is not valid. Correct the prices listed under Invalid prices and save again.',
      'Cannot save: 2 prices are not valid. Correct the prices listed under Invalid prices and save again.',
    ],
    [
      'Impossible d’enregistrer : 0 prix n’est pas valide. Corrigez les prix indiqués sous Prix non valides et enregistrez de nouveau.',
      'Impossible d’enregistrer : 1 prix n’est pas valide. Corrigez les prix indiqués sous Prix non valides et enregistrez de nouveau.',
      'Impossible d’enregistrer : 2 prix ne sont pas valides. Corrigez les prix indiqués sous Prix non valides et enregistrez de nouveau.',
    ],
  ],
];

describe('counted messages on the Pricing page, at 0, 1 and 2', () => {
  it.each(CASES)('%s, in English', (id, values, expected) => {
    expect([0, 1, 2].map((n) => say(english, id, values(n)))).toEqual(expected);
  });

  it.each(CASES)('%s, in French (Canada)', (id, values, _english, expected) => {
    expect([0, 1, 2].map((n) => say(french, id, values(n)))).toEqual(expected);
  });
});
