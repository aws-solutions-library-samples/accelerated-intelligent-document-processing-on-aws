// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The English of the test set page's plurals at 0, 1 and 2, against what the page printed
 * before they were ICU plurals. Where the old text made a wrong or hedged form ("1 fields",
 * "document(s)"), the plural now prints the right one; each such change is named below.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const catalog = en as Record<string, { defaultMessage: string }>;
const format = (name: string, values: Record<string, number>): string => {
  const id = `testStudio.testSetDetail.${name}`;
  return intl.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);
};

describe("the test set page's plurals in English", () => {
  it('counts the fields of a confidence alerts cell', () => {
    // Old: `None of ${fieldCount} fields flagged` (also "None of 1 fields flagged").
    expect(format('noneFlagged', { fields: 0 })).toBe('None of 0 fields flagged');
    expect(format('noneFlagged', { fields: 1 })).toBe('None of 1 field flagged');
    expect(format('noneFlagged', { fields: 2 })).toBe('None of 2 fields flagged');
    // Old: `${alertCount} of ${fieldCount} fields flagged` (also "1 of 1 fields flagged").
    expect(format('someFlagged', { alerts: 1, fields: 0 })).toBe('1 of 0 fields flagged');
    expect(format('someFlagged', { alerts: 1, fields: 1 })).toBe('1 of 1 field flagged');
    expect(format('someFlagged', { alerts: 2, fields: 2 })).toBe('2 of 2 fields flagged');
  });

  it('counts the documents of the arrival and removal notices', () => {
    // Old: `... this set now has ${size} document(s).` and `Removed ${n} document(s).`
    expect(format('documentsArriving', { count: 0 })).toBe('Documents are arriving — this set now has 0 documents.');
    expect(format('documentsArriving', { count: 1 })).toBe('Documents are arriving — this set now has 1 document.');
    expect(format('documentsArriving', { count: 2 })).toBe('Documents are arriving — this set now has 2 documents.');
    expect(format('removed', { count: 0 })).toBe('Removed 0 documents.');
    expect(format('removed', { count: 1 })).toBe('Removed 1 document.');
    expect(format('removed', { count: 2 })).toBe('Removed 2 documents.');
  });

  it('counts the documents of the draft labeling banners', () => {
    // Old: `Draft labeling in progress — ${labeled} of ${total} document(s) labeled. ...`
    const progress = ' labeled. Labels appear here as they complete.';
    expect(format('labelingInProgress', { labeled: 0, total: 0 })).toBe(`Draft labeling in progress — 0 of 0 documents${progress}`);
    expect(format('labelingInProgress', { labeled: 0, total: 1 })).toBe(`Draft labeling in progress — 0 of 1 document${progress}`);
    expect(format('labelingInProgress', { labeled: 1, total: 2 })).toBe(`Draft labeling in progress — 1 of 2 documents${progress}`);
    // Old: ` Skipping ${n} document(s) that already have ground truth.`
    expect(format('labelingSkipping', { count: 0 })).toBe('Skipping 0 documents that already have ground truth.');
    expect(format('labelingSkipping', { count: 1 })).toBe('Skipping 1 document that already has ground truth.');
    expect(format('labelingSkipping', { count: 2 })).toBe('Skipping 2 documents that already have ground truth.');
    // Old: `Draft labeling complete — ${labeled} document(s) labeled[, ${skipped} skipped (already had ground truth)]. Review ...`
    const rest = '. Review the documents with the most confidence alerts first, then publish a version to freeze them as ground truth.';
    expect(format('labelingComplete', { labeled: 0 })).toBe(`Draft labeling complete — 0 documents labeled${rest}`);
    expect(format('labelingComplete', { labeled: 1 })).toBe(`Draft labeling complete — 1 document labeled${rest}`);
    expect(format('labelingComplete', { labeled: 2 })).toBe(`Draft labeling complete — 2 documents labeled${rest}`);
    const skipped = ', 3 skipped (already had ground truth)';
    expect(format('labelingCompleteWithSkips', { labeled: 0, skipped: 3 })).toBe(
      `Draft labeling complete — 0 documents labeled${skipped}${rest}`,
    );
    expect(format('labelingCompleteWithSkips', { labeled: 1, skipped: 3 })).toBe(
      `Draft labeling complete — 1 document labeled${skipped}${rest}`,
    );
    expect(format('labelingCompleteWithSkips', { labeled: 2, skipped: 3 })).toBe(
      `Draft labeling complete — 2 documents labeled${skipped}${rest}`,
    );
  });

  it('keeps the table counts and the stored status as the page printed them', () => {
    expect(format('counterRowsOfMatchingAtLeast', { shown: 50, matches: 73 })).toBe('(50 of 73+ matching)');
    expect(format('counterRowsOfTotal', { shown: 50, total: 120 })).toBe('(50 of 120)');
    const inFlux = (status: string) =>
      intl.formatMessage(
        { id: 'x', defaultMessage: catalog['testStudio.testSetDetail.blockedInFlux'].defaultMessage },
        { status, rawStatus: status.toLowerCase() },
      );
    // Old: `This test set is ${setStatus.toLowerCase()}. Wait for it ...`
    for (const status of ['QUEUED', 'COPYING', 'GENERATING', 'UPDATING', 'READY']) {
      expect(inFlux(status)).toBe(`This test set is ${status.toLowerCase()}. Wait for it to finish before recording a version.`);
    }
  });

  it('shows the thousands separator at 1,200', () => {
    expect(format('counterRowsOfTotal', { shown: 1200, total: 1500 })).toBe('(1,200 of 1,500)');
    expect(format('removed', { count: 1200 })).toBe('Removed 1,200 documents.');
  });
});
