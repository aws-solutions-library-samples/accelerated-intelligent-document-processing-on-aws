// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The page's counted messages at 0, 1 and 2, in English (a real plural, from the extracted
 * catalog) and in French (Canada), where 0 and 1 take the `one` form. The French text is a
 * fixture that only proves the plural branches work.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';

const catalog = en as Record<string, { defaultMessage: string }>;
const english = createIntl({ locale: 'en' });
const FRENCH_ID = 'capacityPlanning.populate.manySuccess';
const FRENCH = '{count, plural, one {# document traité} other {# documents traités}}';
const french = createIntl({ locale: 'fr-CA', messages: { [FRENCH_ID]: FRENCH } });

const say = (id: string, values: Record<string, string | number>, locale: 'en' | 'fr-CA' = 'en'): string =>
  (locale === 'en' ? english : french).formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);

describe('counted messages, in English', () => {
  it.each([
    [
      'capacityPlanning.populate.manySuccess',
      ['Token usage populated for 0 documents', 'Token usage populated for 1 document', 'Token usage populated for 2 documents'],
    ],
    [
      'capacityPlanning.populate.skippedCount',
      [
        '0 documents were skipped due to validation errors:',
        '1 document was skipped due to validation errors:',
        '2 documents were skipped due to validation errors:',
      ],
    ],
    ['capacityPlanning.populate.moreErrors', ['... and 0 more errors', '... and 1 more error', '... and 2 more errors']],
    [
      'capacityPlanning.schedule.addedAt9',
      ['Added 0 time slots at 9:00 AM', 'Added 1 time slot at 9:00 AM', 'Added 2 time slots at 9:00 AM'],
    ],
    [
      'capacityPlanning.exportImport.importedConfigs',
      ['Imported 0 document configurations', 'Imported 1 document configuration', 'Imported 2 document configurations'],
    ],
    [
      'capacityPlanning.exportImport.importedSlots',
      ['Imported 0 schedule entries', 'Imported 1 schedule entry', 'Imported 2 schedule entries'],
    ],
    ['capacityPlanning.documentPicker.matchCount', ['0 matches', '1 match', '2 matches']],
  ])('%s', (id, expected) => {
    expect([0, 1, 2].map((count) => say(id, { count }))).toEqual(expected);
  });

  it('says how many documents were read and how many older ones were not', () => {
    const id = 'capacityPlanning.populate.samplingNote';
    expect(say(id, { readCount: 25, olderCount: 1 })).toBe(
      'Read 25 completed documents; 1 older one has not been read yet. Choose Populate again to read them.',
    );
    expect(say(id, { readCount: 25, olderCount: 3 })).toBe(
      'Read 25 completed documents; 3 older ones have not been read yet. Choose Populate again to read them.',
    );
  });

  it('makes the sentence agree with how many documents could not be read', () => {
    const id = 'capacityPlanning.populate.skippedUnreadable';
    expect(say(id, { unreadable: 1, total: 2 })).toBe(
      '1 of 2 recent documents could not be read and was left out. Try again to include it.',
    );
    expect(say(id, { unreadable: 2, total: 25 })).toBe(
      '2 of 25 recent documents could not be read and were left out. Try again to include them.',
    );
  });

  it('says how many documents are selected, with the same word at any count', () => {
    expect([0, 1, 2].map((count) => say('capacityPlanning.documentPicker.selectedCounter', { count }))).toEqual([
      '(0 selected)',
      '(1 selected)',
      '(2 selected)',
    ]);
  });
});

describe('counted messages, in French (Canada)', () => {
  it('puts 0 and 1 in the one form', () => {
    expect([0, 1, 2].map((count) => say('capacityPlanning.populate.manySuccess', { count }, 'fr-CA'))).toEqual([
      '0 document traité',
      '1 document traité',
      '2 documents traités',
    ]);
  });
});
