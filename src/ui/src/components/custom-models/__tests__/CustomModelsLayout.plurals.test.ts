// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Custom Models page's counted messages at 0, 1 and 2: the English from the extracted
 * catalog, and the French (Canada) from the committed `fr-CA.json`, so the French is the text
 * that ships. French puts 0 and 1 in the `one` form. The delete dialog never opens with 0 jobs
 * selected, and the partial-list notice needs at least one job; 0 is here for the French rule.
 * Spaces compare as plain spaces, since the French uses no-break ones.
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

const count = (n: number): Values => ({ count: n });

const CASES: readonly Case[] = [
  [
    'customModels.layout.deleteConfirm',
    (n) => ({ count: n, jobName: 'invoice-v1' }),
    [
      'Are you sure you want to delete 0 fine-tuning jobs?',
      'Are you sure you want to delete the fine-tuning job "invoice-v1"?',
      'Are you sure you want to delete 2 fine-tuning jobs?',
    ],
    [
      'Voulez-vous vraiment supprimer le travail de réglage précis « invoice-v1 »?',
      'Voulez-vous vraiment supprimer le travail de réglage précis « invoice-v1 »?',
      'Voulez-vous vraiment supprimer 2 travaux de réglage précis?',
    ],
  ],
  [
    'customModels.layout.deleteTitle',
    count,
    ['Delete Fine-tuning Jobs', 'Delete Fine-tuning Job', 'Delete Fine-tuning Jobs'],
    ['Supprimer le travail de réglage précis', 'Supprimer le travail de réglage précis', 'Supprimer les travaux de réglage précis'],
  ],
  [
    'customModels.layout.partialListContent',
    count,
    [
      'Showing the first 0 fine-tuning jobs. There are more than this page can load.',
      'Showing the first 1 fine-tuning job. There are more than this page can load.',
      'Showing the first 2 fine-tuning jobs. There are more than this page can load.',
    ],
    [
      'Affichage de 0 travail de réglage précis. Il y en a plus que cette page ne peut en charger.',
      'Affichage de 1 travail de réglage précis. Il y en a plus que cette page ne peut en charger.',
      'Affichage des 2 premiers travaux de réglage précis. Il y en a plus que cette page ne peut en charger.',
    ],
  ],
  [
    'customModels.layout.testSetOptionDescription',
    count,
    ['0 documents', '1 document', '2 documents'],
    ['0 document', '1 document', '2 documents'],
  ],
];

describe('counted messages on the Custom Models page, at 0, 1 and 2', () => {
  it.each(CASES)('%s, in English', (id, values, expected) => {
    expect([0, 1, 2].map((n) => say(english, id, values(n)))).toEqual(expected);
  });

  it.each(CASES)('%s, in French (Canada)', (id, values, _english, expected) => {
    expect([0, 1, 2].map((n) => say(french, id, values(n)))).toEqual(expected);
  });
});
