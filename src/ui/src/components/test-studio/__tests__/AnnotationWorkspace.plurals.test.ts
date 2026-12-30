// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The queue page's English plurals, now ICU messages, at 0, 1 and 2: each prints what the
 * code that built it by hand printed (`plural()`, `=== 1 ? '' : 's'`, `'es'`), except the
 * draft labeling notice, whose `document(s)` is now a real plural.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const english = createIntl({ locale: 'en', defaultLocale: 'en' });
const catalog = en as Record<string, { defaultMessage: string }>;

const format = (name: string, values: Record<string, string | number>): string => {
  const id = `testStudio.annotationWorkspace.${name}`;
  expect(catalog[id], id).toBeDefined();
  return english.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);
};

/** What the old `plural(n, 'document')` printed. */
const oldPlural = (n: number, word: string): string => `${n} ${word}${n === 1 ? '' : 's'}`;

describe('the queue page plurals in English', () => {
  it.each([0, 1, 2])('prints the old notices for %i documents', (n) => {
    expect(format('assignedDocuments', { count: n, email: 'a@x.com' })).toBe(`Assigned ${oldPlural(n, 'document')} to a@x.com.`);
    expect(format('unassignedDocuments', { count: n })).toBe(`Unassigned ${oldPlural(n, 'document')}.`);
    expect(format('claimedMany', { count: n })).toBe(`Claimed ${n} document${n === 1 ? '' : 's'}. Work them in Home › Tasks.`);
    expect(format('claimFailed', { count: n, keys: 'a.pdf' })).toBe(
      `${n} document${n === 1 ? ' was' : 's were'} not claimed, usually because another Annotator took ${n === 1 ? 'it' : 'them'} first: a.pdf`,
    );
    expect(format('matches', { count: n })).toBe(`${n} match${n === 1 ? '' : 'es'}`);
  });

  it('agrees the status note and the ordering note with their count, where develop printed "1 documents"', () => {
    expect(format('statusNote', { completed: 0, total: 0 })).toBe('0 of 0 documents completed');
    expect(format('statusNote', { completed: 1, total: 1 })).toBe('1 of 1 document completed');
    expect(format('statusNote', { completed: 1, total: 2 })).toBe('1 of 2 documents completed');
    expect(format('orderingCovers', { inspected: 0, total: 5 })).toBe('Ordering covers the 0 documents examined so far, not all 5.');
    expect(format('orderingCovers', { inspected: 1, total: 5 })).toBe('Ordering covers the 1 document examined so far, not all 5.');
    expect(format('orderingCovers', { inspected: 2, total: 5 })).toBe('Ordering covers the 2 documents examined so far, not all 5.');
  });

  it('prints the preparing notice as before, its count now a plural for other languages', () => {
    const tail = ' This happens once, in the background; this page refreshes itself.';
    for (const n of [0, 1, 2]) {
      expect(format('preparingBody', { ready: n, total: 9 })).toBe(
        `Reading the labels of this test set's documents (${n} of 9 ready).${tail}`,
      );
    }
  });

  it('words the draft labeling progress with a real plural instead of document(s)', () => {
    const tail = ' Documents appear in the queue as they finish — this page refreshes itself, no need to reload.';
    expect(format('labelingProgress', { labeled: 0, total: 0 })).toBe(`0 of 0 documents labeled.${tail}`);
    expect(format('labelingProgress', { labeled: 0, total: 1 })).toBe(`0 of 1 document labeled.${tail}`);
    expect(format('labelingProgress', { labeled: 1, total: 2 })).toBe(`1 of 2 documents labeled.${tail}`);
  });
});
