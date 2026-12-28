// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * French (Canada) lines that count part of a total, with the committed catalog. The English puts the plural on the
 * total ("{completed} of {total, plural, …} files processed") and the build's parity check keeps each argument's kind,
 * so the French cannot branch on the count: the count stands alone and every word that agrees goes with the total
 * (« 1 sur 3 fichiers traités »). The defect put the total's plural noun right after the count (« 1 fichiers sur 3
 * traités »), as reviewQueues.queueProgress.completed once did; the losing-labels warning put a plural noun after a
 * selection of one (« 1 des 1 documents sélectionnés »). French puts 0 and 1 in the singular, so each line is read at
 * a count of 0, 1 and 2 under a total of 3, and at 1 of 1.
 */

import { IntlMessageFormat } from 'intl-messageformat';
import { describe, expect, it } from 'vitest';

import frCA from '../fr-CA.json';

const FR_CA = frCA as Record<string, { message: string }>;

/** One entry formatted in fr-CA, with the locale's no-break spaces made plain so the expectations read as text. */
const line = (id: string, values: Record<string, number | string>): string =>
  String(new IntlMessageFormat(FR_CA[id].message, 'fr-CA').format(values)).replace(/[\u00a0\u202f]/g, ' ');

/** The counts each line is read at: 0, 1 and 2 of 3, then 1 of 1. */
const COUNTS: ReadonlyArray<readonly [number, number]> = [
  [0, 3],
  [1, 3],
  [2, 3],
  [1, 1],
];

type Entry = {
  readonly id: string;
  readonly values: (count: number, total: number) => Record<string, number | string>;
  /** The line at each of COUNTS, in order. */
  readonly lines: readonly [string, string, string, string];
};

const ENTRIES: readonly Entry[] = [
  {
    id: 'documents.downloadProgress.files',
    values: (count, total) => ({ completed: count, total }),
    lines: ['0 sur 3 fichiers traités', '1 sur 3 fichiers traités', '2 sur 3 fichiers traités', '1 sur 1 fichier traité'],
  },
  {
    id: 'documents.downloadProgress.filesAndDocuments',
    values: (count, total) => ({ completed: count, total, documentsCompleted: count, documentsTotal: total }),
    lines: [
      '0 sur 3 fichiers traités · 0 sur 3 documents',
      '1 sur 3 fichiers traités · 1 sur 3 documents',
      '2 sur 3 fichiers traités · 2 sur 3 documents',
      '1 sur 1 fichier traité · 1 sur 1 document',
    ],
  },
  {
    id: 'documents.evaluationReport.tile.extractionHint',
    values: (count, total) => ({ matched: count, total }),
    lines: [
      '0 sur 3 champs correspondants',
      '1 sur 3 champs correspondants',
      '2 sur 3 champs correspondants',
      '1 sur 1 champ correspondant',
    ],
  },
  {
    id: 'documents.evaluationReport.tile.splitHint',
    values: (count, total) => ({ correct: count, total, score: '50 %' }),
    lines: [
      '0 sur 3 sections · dans l’ordre 50 %',
      '1 sur 3 sections · dans l’ordre 50 %',
      '2 sur 3 sections · dans l’ordre 50 %',
      '1 sur 1 section · dans l’ordre 50 %',
    ],
  },
  {
    id: 'documents.formField.coverage',
    values: (count, total) => ({ located: count, total }),
    lines: [
      '0 sur 3 champs dotés d’une zone de délimitation',
      '1 sur 3 champs dotés d’une zone de délimitation',
      '2 sur 3 champs dotés d’une zone de délimitation',
      '1 sur 1 champ doté d’une zone de délimitation',
    ],
  },
  {
    id: 'documents.formField.coverageInSection',
    values: (count, total) => ({ located: count, total }),
    lines: [
      '0 sur 3 champs dotés d’une zone de délimitation dans cette section',
      '1 sur 3 champs dotés d’une zone de délimitation dans cette section',
      '2 sur 3 champs dotés d’une zone de délimitation dans cette section',
      '1 sur 1 champ doté d’une zone de délimitation dans cette section',
    ],
  },
];

const CASES = ENTRIES.flatMap(({ id, values, lines }) =>
  COUNTS.map(([count, total], i) => [id, count, total, values(count, total), lines[i]] as const),
);

/** The losing-labels warning at 0, 1 and 2 documents without ground truth: its noun follows that count. */
const WARNING_CASES: ReadonlyArray<readonly [number, number, string]> = [
  [0, 3, '0 document sélectionné sur 3 n’a pas de vérité terrain'],
  [1, 3, '1 document sélectionné sur 3 n’a pas de vérité terrain'],
  [2, 3, '2 documents sélectionnés sur 3 n’ont pas de vérité terrain'],
  [1, 1, '1 document sélectionné sur 1 n’a pas de vérité terrain'],
];

describe('French (Canada) counts of a total', () => {
  it.each(CASES)('%s at %i of %i reads with nothing that disagrees with the count', (id, _count, _total, values, expected) => {
    expect(line(id, values)).toBe(expected);
  });

  it.each(WARNING_CASES)(
    'the losing-labels warning at %i of %i selected puts the noun after the documents without ground truth',
    (unlabeledCount, selectedCount, expected) => {
      expect(line('testStudio.addProcessedDocuments.losesLabelsBody', { labelState: 'étiqueté', unlabeledCount, selectedCount })).toContain(
        expected,
      );
    },
  );
});
