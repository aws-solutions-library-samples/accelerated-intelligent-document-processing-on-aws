// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Documents table's Status and Review Status columns sort by the text they show, in the
 * UI's language, not by the stored value: in French (Canada), with the real catalog, a FAILED
 * document (A ÉCHOUÉ) sorts before a COMPLETED one (TERMINÉ), where the stored values put
 * COMPLETED first.
 */

import { describe, expect, it } from 'vitest';
import { createIntl } from 'react-intl';

import frCA from '../../../i18n/fr-CA.json';
import { COLUMN_DEFINITIONS_MAIN, type MappedDocument } from '../documents-table-config';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const intl = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR_CA });

const doc = (objectKey: string, overrides: Partial<MappedDocument>): MappedDocument => ({ objectKey, ...overrides }) as MappedDocument;

const sortedKeys = (columnId: string, docs: MappedDocument[]): string[] => {
  const column = COLUMN_DEFINITIONS_MAIN([], 'PRODUCTION', false, intl).find((c) => c.id === columnId);
  if (!column) throw new Error(`no ${columnId} column`);
  // As useCollection sorts: the column's comparator, else its sortingField's value.
  const field = column.sortingField as keyof MappedDocument;
  const comparator = column.sortingComparator ?? ((a, b) => String(a[field] ?? '').localeCompare(String(b[field] ?? '')));
  return [...docs].sort(comparator).map((d) => d.objectKey);
};

describe('the Documents table in French (Canada)', () => {
  it('sorts Status by the status shown', () => {
    const docs = [doc('done.pdf', { objectStatus: 'COMPLETED' }), doc('broken.pdf', { objectStatus: 'FAILED' })];
    expect(sortedKeys('objectStatus', docs)).toEqual(['broken.pdf', 'done.pdf']);
  });

  it('sorts Review Status by the review status shown', () => {
    const docs = [
      doc('reviewed.pdf', { hitlTriggered: true, hitlCompleted: true, hitlStatus: 'Completed' }),
      doc('review-failed.pdf', { hitlTriggered: true, hitlStatus: 'failed' }),
    ];
    // Échec de la révision, then Révision terminée.
    expect(sortedKeys('hitlStatus', docs)).toEqual(['review-failed.pdf', 'reviewed.pdf']);
  });
});

describe('the Documents table test view in French (Canada)', () => {
  it('sorts the test run column in the UI language', () => {
    // French (Canada) orders accents from the end of the word: "côte" before "coté".
    const column = COLUMN_DEFINITIONS_MAIN([], 'TEST', false, intl).find((c) => c.id === 'testRunId');
    if (!column?.sortingComparator) throw new Error('no sortable testRunId column');
    const docs = [doc('coté-20260101-000000/a.pdf', {}), doc('côte-20260101-000000/a.pdf', {})];
    expect([...docs].sort(column.sortingComparator).map((d) => d.objectKey)).toEqual([
      'côte-20260101-000000/a.pdf',
      'coté-20260101-000000/a.pdf',
    ]);
  });
});
