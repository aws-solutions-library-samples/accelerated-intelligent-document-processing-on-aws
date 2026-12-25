// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { describe, expect, it } from 'vitest';

import { compareByShownText, compareByValue, compareValues } from '../collate';

describe('compareByShownText', () => {
  const sorted = (items: string[], locale: string, shown: (item: string) => string = (item) => item, tieBreak?: (item: string) => string) =>
    [...items].sort(compareByShownText(shown, locale, tieBreak));

  it('orders by the text shown, not the value', () => {
    const labels: Record<string, string> = { COMPLETE: 'TERMINÉE', FAILED: 'ÉCHEC' };
    expect(sorted(['COMPLETE', 'FAILED'], 'fr-CA', (code) => labels[code])).toEqual(['FAILED', 'COMPLETE']);
  });

  it("collates for the locale it is given, not the runtime's", () => {
    // French (Canada) compares accents from the end of the word; English from the start.
    expect(sorted(['coté', 'côte'], 'fr-CA')).toEqual(['côte', 'coté']);
    expect(sorted(['coté', 'côte'], 'en')).toEqual(['coté', 'côte']);
  });

  it('breaks a tie between two values that read the same with the tie-break', () => {
    expect(
      sorted(
        ['b', 'a'],
        'en',
        () => 'same',
        (item) => item,
      ),
    ).toEqual(['a', 'b']);
    expect(sorted(['b', 'a'], 'en', () => 'same')).toEqual(['b', 'a']);
  });
});

describe('compareValues', () => {
  const fr = new Intl.Collator('fr-CA');

  it('collates two strings for the collator it is given', () => {
    expect(compareValues(fr, 'côte', 'coté')).toBeLessThan(0);
    expect(compareValues(new Intl.Collator('en'), 'côte', 'coté')).toBeGreaterThan(0);
  });

  it('keeps numbers in numeric order, not text order', () => {
    expect([10, 9, 100].sort((a, b) => compareValues(fr, a, b))).toEqual([9, 10, 100]);
  });

  it('counts a missing value as an empty string, as the collection hook does', () => {
    expect(compareValues(fr, undefined, 'a')).toBeLessThan(0);
    expect(compareValues(fr, null, undefined)).toBe(0);
  });
});

describe('compareByValue', () => {
  it('orders by the value it reads, collated for the locale', () => {
    const rows = [{ data: { name: 'coté' } }, { data: { name: 'côte' } }];
    expect(rows.sort(compareByValue((row: (typeof rows)[number]) => row.data.name, 'fr-CA')).map((row) => row.data.name)).toEqual([
      'côte',
      'coté',
    ]);
  });
});
