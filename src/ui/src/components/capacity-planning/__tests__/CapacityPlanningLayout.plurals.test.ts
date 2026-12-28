// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The page's counted messages at 0, 1 and 2: the English from the extracted catalog, and the
 * French (Canada) from the committed `fr-CA.json`, so the French is the text that ships. French
 * puts 0 and 1 in the `one` form. The sampling note counts two things, so it is read once for
 * each. Spaces compare as plain spaces, since the French uses no-break ones.
 */
import { createIntl, type IntlShape } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { formatFixed } from '../../../i18n/format';
import { latencyInMinutes } from '../CapacityPlanningLayout';

type Values = Record<string, string | number>;
type AtZeroOneTwo = readonly [string, string, string];
type Case = readonly [name: string, id: string, values: (n: number) => Values, english: AtZeroOneTwo, french: AtZeroOneTwo];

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

const strong = (chunks: string[]): string => `<strong>${chunks.join('')}</strong>`;
const say = (intl: IntlShape, id: string, values: Values): string =>
  intl.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, { ...values, strong }).replace(/\s+/g, ' ');

const count = (n: number): Values => ({ count: n });

const CASES: readonly Case[] = [
  [
    'capacityPlanning.documentPicker.matchCount',
    'capacityPlanning.documentPicker.matchCount',
    count,
    ['0 matches', '1 match', '2 matches'],
    ['0 résultat', '1 résultat', '2 résultats'],
  ],
  [
    'capacityPlanning.documentPicker.selectedCounter',
    'capacityPlanning.documentPicker.selectedCounter',
    count,
    ['(0 selected)', '(1 selected)', '(2 selected)'],
    ['(0 sélectionné)', '(1 sélectionné)', '(2 sélectionnés)'],
  ],
  [
    'capacityPlanning.exportImport.importedConfigs',
    'capacityPlanning.exportImport.importedConfigs',
    count,
    ['Imported 0 document configurations', 'Imported 1 document configuration', 'Imported 2 document configurations'],
    ['0 configuration de document importée', '1 configuration de document importée', '2 configurations de document importées'],
  ],
  [
    'capacityPlanning.exportImport.importedSlots',
    'capacityPlanning.exportImport.importedSlots',
    count,
    ['Imported 0 schedule entries', 'Imported 1 schedule entry', 'Imported 2 schedule entries'],
    ['0 entrée d’horaire importée', '1 entrée d’horaire importée', '2 entrées d’horaire importées'],
  ],
  [
    'capacityPlanning.populate.manyMulti',
    'capacityPlanning.populate.manyMulti',
    count,
    [
      '0 multi-section documents were included. Token values for multi-section documents are divided equally among their document classes.',
      '1 multi-section document was included. Token values for multi-section documents are divided equally among their document classes.',
      '2 multi-section documents were included. Token values for multi-section documents are divided equally among their document classes.',
    ],
    [
      '0 document à plusieurs sections a été inclus. Les valeurs de jetons des documents à plusieurs sections sont réparties également entre leurs classes de document.',
      '1 document à plusieurs sections a été inclus. Les valeurs de jetons des documents à plusieurs sections sont réparties également entre leurs classes de document.',
      '2 documents à plusieurs sections ont été inclus. Les valeurs de jetons des documents à plusieurs sections sont réparties également entre leurs classes de document.',
    ],
  ],
  [
    'capacityPlanning.populate.manyPopulated',
    'capacityPlanning.populate.manyPopulated',
    count,
    [
      'Populated token usage for <strong>0 documents</strong>',
      'Populated token usage for <strong>1 document</strong>',
      'Populated token usage for <strong>2 documents</strong>',
    ],
    [
      'Utilisation des jetons remplie pour <strong>0 document</strong>',
      'Utilisation des jetons remplie pour <strong>1 document</strong>',
      'Utilisation des jetons remplie pour <strong>2 documents</strong>',
    ],
  ],
  [
    'capacityPlanning.populate.manySuccess',
    'capacityPlanning.populate.manySuccess',
    count,
    ['Token usage populated for 0 documents', 'Token usage populated for 1 document', 'Token usage populated for 2 documents'],
    [
      'Utilisation des jetons remplie à partir de 0 document',
      'Utilisation des jetons remplie à partir de 1 document',
      'Utilisation des jetons remplie à partir de 2 documents',
    ],
  ],
  [
    'capacityPlanning.populate.moreErrors',
    'capacityPlanning.populate.moreErrors',
    count,
    ['... and 0 more errors', '... and 1 more error', '... and 2 more errors'],
    ['… et 0 autre erreur', '… et 1 autre erreur', '… et 2 autres erreurs'],
  ],
  [
    'capacityPlanning.populate.multiRows',
    'capacityPlanning.populate.multiRows',
    (n) => ({ count: n, classes: 'W2, Paystub' }),
    [
      'Created 0 rows (one per document class: W2, Paystub). Token values are divided equally as an estimate.',
      'Created 1 row (one per document class: W2, Paystub). Token values are divided equally as an estimate.',
      'Created 2 rows (one per document class: W2, Paystub). Token values are divided equally as an estimate.',
    ],
    [
      '0 ligne créée (une par classe de document : W2, Paystub). Les valeurs de jetons sont réparties également à titre d’estimation.',
      '1 ligne créée (une par classe de document : W2, Paystub). Les valeurs de jetons sont réparties également à titre d’estimation.',
      '2 lignes créées (une par classe de document : W2, Paystub). Les valeurs de jetons sont réparties également à titre d’estimation.',
    ],
  ],
  [
    'capacityPlanning.populate.samplingNote, by documents read',
    'capacityPlanning.populate.samplingNote',
    (n) => ({ readCount: n, olderCount: 3 }),
    [
      'Read 0 completed documents; 3 older ones have not been read yet. Choose Populate again to read them.',
      'Read 1 completed document; 3 older ones have not been read yet. Choose Populate again to read them.',
      'Read 2 completed documents; 3 older ones have not been read yet. Choose Populate again to read them.',
    ],
    [
      '0 document terminé lu; 3 documents plus anciens n’ont pas encore été lus. Choisissez de nouveau Remplir pour les lire.',
      '1 document terminé lu; 3 documents plus anciens n’ont pas encore été lus. Choisissez de nouveau Remplir pour les lire.',
      '2 documents terminés lus; 3 documents plus anciens n’ont pas encore été lus. Choisissez de nouveau Remplir pour les lire.',
    ],
  ],
  [
    'capacityPlanning.populate.samplingNote, by older documents left',
    'capacityPlanning.populate.samplingNote',
    (n) => ({ readCount: 25, olderCount: n }),
    [
      'Read 25 completed documents; 0 older ones have not been read yet. Choose Populate again to read them.',
      'Read 25 completed documents; 1 older one has not been read yet. Choose Populate again to read it.',
      'Read 25 completed documents; 2 older ones have not been read yet. Choose Populate again to read them.',
    ],
    [
      '25 documents terminés lus; 0 document plus ancien n’a pas encore été lu. Choisissez de nouveau Remplir pour le lire.',
      '25 documents terminés lus; 1 document plus ancien n’a pas encore été lu. Choisissez de nouveau Remplir pour le lire.',
      '25 documents terminés lus; 2 documents plus anciens n’ont pas encore été lus. Choisissez de nouveau Remplir pour les lire.',
    ],
  ],
  [
    'capacityPlanning.populate.skippedCount',
    'capacityPlanning.populate.skippedCount',
    count,
    [
      '0 documents were skipped due to validation errors:',
      '1 document was skipped due to validation errors:',
      '2 documents were skipped due to validation errors:',
    ],
    [
      '0 document a été ignoré en raison d’erreurs de validation :',
      '1 document a été ignoré en raison d’erreurs de validation :',
      '2 documents ont été ignorés en raison d’erreurs de validation :',
    ],
  ],
  [
    'capacityPlanning.populate.skippedUnreadable',
    'capacityPlanning.populate.skippedUnreadable',
    (n) => ({ unreadable: n, total: 25 }),
    [
      '0 of 25 recent documents could not be read and were left out. Try again to include them.',
      '1 of 25 recent documents could not be read and was left out. Try again to include it.',
      '2 of 25 recent documents could not be read and were left out. Try again to include them.',
    ],
    [
      '0 document récent sur 25 n’a pas pu être lu et a été exclu. Réessayez pour l’inclure.',
      '1 document récent sur 25 n’a pas pu être lu et a été exclu. Réessayez pour l’inclure.',
      '2 documents récents sur 25 n’ont pas pu être lus et ont été exclus. Réessayez pour les inclure.',
    ],
  ],
  [
    'capacityPlanning.schedule.addedAt9',
    'capacityPlanning.schedule.addedAt9',
    count,
    ['Added 0 time slots at 9:00 AM', 'Added 1 time slot at 9:00 AM', 'Added 2 time slots at 9:00 AM'],
    ['0 plage horaire ajoutée à 9 h 00', '1 plage horaire ajoutée à 9 h 00', '2 plages horaires ajoutées à 9 h 00'],
  ],
  [
    'capacityPlanning.schedule.addedBusinessHours',
    'capacityPlanning.schedule.addedBusinessHours',
    count,
    [
      'Added 0 time slots for business hours (8 AM - 6 PM). Update docs/hour values as needed.',
      'Added 1 time slot for business hours (8 AM - 6 PM). Update docs/hour values as needed.',
      'Added 2 time slots for business hours (8 AM - 6 PM). Update docs/hour values as needed.',
    ],
    [
      '0 plage horaire ajoutée pour les heures ouvrables (8 h à 18 h). Modifiez les valeurs de documents par heure au besoin.',
      '1 plage horaire ajoutée pour les heures ouvrables (8 h à 18 h). Modifiez les valeurs de documents par heure au besoin.',
      '2 plages horaires ajoutées pour les heures ouvrables (8 h à 18 h). Modifiez les valeurs de documents par heure au besoin.',
    ],
  ],
  [
    'capacityPlanning.schedule.addedFullDay',
    'capacityPlanning.schedule.addedFullDay',
    count,
    [
      'Added 0 time slots for full day (24 hours). Update docs/hour values as needed.',
      'Added 1 time slot for full day (24 hours). Update docs/hour values as needed.',
      'Added 2 time slots for full day (24 hours). Update docs/hour values as needed.',
    ],
    [
      '0 plage horaire ajoutée pour la journée complète (24 h). Modifiez les valeurs de documents par heure au besoin.',
      '1 plage horaire ajoutée pour la journée complète (24 h). Modifiez les valeurs de documents par heure au besoin.',
      '2 plages horaires ajoutées pour la journée complète (24 h). Modifiez les valeurs de documents par heure au besoin.',
    ],
  ],
  [
    'capacityPlanning.tokens.average',
    'capacityPlanning.tokens.average',
    (n) => ({ tokens: '900', count: n }),
    [
      '📊 <strong>Average Load:</strong> 900 tokens/hour across 0 active hours',
      '📊 <strong>Average Load:</strong> 900 tokens/hour across 1 active hour',
      '📊 <strong>Average Load:</strong> 900 tokens/hour across 2 active hours',
    ],
    [
      '📊 <strong>Charge moyenne :</strong> 900 jetons/heure sur 0 heure active',
      '📊 <strong>Charge moyenne :</strong> 900 jetons/heure sur 1 heure active',
      '📊 <strong>Charge moyenne :</strong> 900 jetons/heure sur 2 heures actives',
    ],
  ],
];

describe('counted messages at 0, 1 and 2', () => {
  it.each(CASES)('%s, in English', (_name, id, values, expected) => {
    expect([0, 1, 2].map((n) => say(english, id, values(n)))).toEqual(expected);
  });

  it.each(CASES)('%s, in French (Canada)', (_name, id, values, _english, expected) => {
    expect([0, 1, 2].map((n) => say(french, id, values(n)))).toEqual(expected);
  });
});

it('keeps the line break of the schedule CSV error in French (Canada)', () => {
  const id = 'capacityPlanning.exportImport.scheduleParseError';
  const text = french.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, { br: '\n' });
  expect(text.split('\n')).toHaveLength(2);
  expect(text.split('\n')[1]).toMatch(/Hour,Document Type,Docs Per Hour$/);
});

describe('the maximum latency in minutes, beside its input', () => {
  // 30, 60, 90, 119 and 120 seconds: 0.5, 1.0, 1.5, 2.0 (1.98 shown and counted as 2.0) and 2.0 minutes.
  const SECONDS = ['30', '60', '90', '119', '120'];
  const minutes = (intl: IntlShape, locale: 'en' | 'fr-CA', seconds: string): string =>
    say(
      intl,
      'capacityPlanning.processing.equalsMinutes',
      latencyInMinutes(seconds, (value, digits) => formatFixed(value, locale, digits)),
    );

  it('reads "minutes" after any number in English, as before', () => {
    expect(SECONDS.map((seconds) => minutes(english, 'en', seconds))).toEqual([
      '= 0.5 minutes',
      '= 1.0 minutes',
      '= 1.5 minutes',
      '= 2.0 minutes',
      '= 2.0 minutes',
    ]);
  });

  it('takes the singular below 2 in French (Canada), counting the number shown', () => {
    expect(SECONDS.map((seconds) => minutes(french, 'fr-CA', seconds))).toEqual([
      '= 0,5 minute',
      '= 1,0 minute',
      '= 1,5 minute',
      '= 2,0 minutes',
      '= 2,0 minutes',
    ]);
  });
});
