// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The evaluation report's attribute table sorts field names in the UI's language. French
 * (Canada) orders accents from the end of the word, so "côte" comes before "coté"; the
 * browser's English collation, which this column used, puts them the other way round.
 */

import { describe, expect, it, vi } from 'vitest';

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));

import { sortAttributeRows } from '../EvaluationReport';
import type { ComparisonRow } from '../evaluationReportModel';

const row = (name: string, score: number | null): ComparisonRow => ({
  key: name,
  name,
  expected: null,
  actual: null,
  matched: false,
  score,
  weight: null,
  method: null,
  reason: null,
  confidence: null,
  confidenceThreshold: null,
});

const ROWS = [row('coté', 0.5), row('côte', null), row('alpha', 1)];
const names = (rows: ComparisonRow[]) => rows.map((r) => r.name);

describe('sortAttributeRows', () => {
  it('sorts field names in the UI language, both ways', () => {
    expect(names(sortAttributeRows(ROWS, { sortingColumn: { sortingField: 'name' } }, 'fr-CA'))).toEqual(['alpha', 'côte', 'coté']);
    expect(names(sortAttributeRows(ROWS, { sortingColumn: { sortingField: 'name' }, isDescending: true }, 'fr-CA'))).toEqual([
      'coté',
      'côte',
      'alpha',
    ]);
  });

  it('sorts by score with an unscored row lowest, and keeps the order when nothing is sorted', () => {
    expect(names(sortAttributeRows(ROWS, { sortingColumn: { sortingField: 'score' } }, 'fr-CA'))).toEqual(['côte', 'coté', 'alpha']);
    expect(sortAttributeRows(ROWS, null, 'fr-CA')).toBe(ROWS);
  });
});
