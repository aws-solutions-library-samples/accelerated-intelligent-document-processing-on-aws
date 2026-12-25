// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { describe, expect, it } from 'vitest';

import { compareByShownText } from '../collate';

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
