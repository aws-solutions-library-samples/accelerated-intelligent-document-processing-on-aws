// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * French (Canada) lines that count part of a total, with the committed catalog. The English puts the plural on the
 * total ("{completed} of {total, plural, …} files processed") and the build's parity check keeps each argument's kind,
 * so the French cannot branch on the count: the count stands alone and every word that agrees goes with the total
 * (« 1 sur 3 fichiers traités »). The defect put the total's plural noun right after the count (« 1 fichiers sur 3
 * traités »), as reviewQueues.queueProgress.completed once did; the losing-labels warning put a plural noun after a
 * selection of one (« 1 des 1 documents sélectionnés »).
 */

import { IntlMessageFormat } from 'intl-messageformat';
import { describe, expect, it } from 'vitest';

import frCA from '../fr-CA.json';

const FR_CA = frCA as Record<string, { message: string }>;

/** One entry formatted in fr-CA, with the locale's no-break spaces made plain so the expectations read as text. */
const line = (id: string, values: Record<string, number | string>): string =>
  String(new IntlMessageFormat(FR_CA[id].message, 'fr-CA').format(values)).replace(/[\u00a0\u202f]/g, ' ');

const CASES: ReadonlyArray<readonly [string, Record<string, number | string>, string]> = [
  ['documents.downloadProgress.files', { completed: 1, total: 3 }, '1 sur 3 fichiers traités'],
  ['documents.downloadProgress.files', { completed: 0, total: 1 }, '0 sur 1 fichier traité'],
  [
    'documents.downloadProgress.filesAndDocuments',
    { completed: 1, total: 3, documentsCompleted: 1, documentsTotal: 2 },
    '1 sur 3 fichiers traités · 1 sur 2 documents',
  ],
  [
    'documents.downloadProgress.filesAndDocuments',
    { completed: 2000, total: 2000, documentsCompleted: 0, documentsTotal: 1 },
    '2 000 sur 2 000 fichiers traités · 0 sur 1 document',
  ],
  ['documents.evaluationReport.tile.extractionHint', { matched: 1, total: 3 }, '1 sur 3 champs correspondants'],
  ['documents.evaluationReport.tile.extractionHint', { matched: 0, total: 1 }, '0 sur 1 champ correspondant'],
  ['documents.evaluationReport.tile.splitHint', { correct: 1, total: 3, score: '50 %' }, '1 sur 3 sections · dans l’ordre 50 %'],
  ['documents.formField.coverage', { located: 1, total: 5 }, '1 sur 5 champs dotés d’une zone de délimitation'],
  ['documents.formField.coverage', { located: 1, total: 1 }, '1 sur 1 champ doté d’une zone de délimitation'],
  ['documents.formField.coverageInSection', { located: 0, total: 5 }, '0 sur 5 champs dotés d’une zone de délimitation dans cette section'],
];

describe('French (Canada) counts of a total', () => {
  it.each(CASES)('%s with %o reads %s, with nothing that disagrees with the count', (id, values, expected) => {
    expect(line(id, values)).toBe(expected);
  });

  it('the losing-labels warning puts the noun after the documents without ground truth, not after the selection', () => {
    const id = 'testStudio.addProcessedDocuments.losesLabelsBody';
    expect(line(id, { labelState: 'étiqueté', unlabeledCount: 1, selectedCount: 1 })).toContain(
      '1 document sélectionné sur 1 n’a pas de vérité terrain',
    );
    expect(line(id, { labelState: 'étiqueté', unlabeledCount: 2, selectedCount: 3 })).toContain(
      '2 documents sélectionnés sur 3 n’ont pas de vérité terrain',
    );
  });
});
