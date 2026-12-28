// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The English of the Generate draft labels dialog's plurals at 0, 1 and 2, against what the
 * dialog printed before. The old "document(s)" now reads "document" or "documents".
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const catalog = en as Record<string, { defaultMessage: string }>;
const format = (name: string, values: Record<string, string | number>): string => {
  const id = `testStudio.generateDraftLabels.${name}`;
  return intl.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);
};

describe("the Generate draft labels dialog's plurals in English", () => {
  it('counts the documents of the header, the button, the warning and the selection', () => {
    // Old: `${testSetId} · ${n} document(s)`
    expect(format('headerDescription', { testSetId: 'ts1', count: 0 })).toBe('ts1 · 0 documents');
    expect(format('headerDescription', { testSetId: 'ts1', count: 1 })).toBe('ts1 · 1 document');
    expect(format('headerDescription', { testSetId: 'ts1', count: 2 })).toBe('ts1 · 2 documents');
    // Old: `Label ${n} document(s)` (never at 0: the button reads "Nothing to label" then)
    expect(format('labelCount', { count: 1 })).toBe('Label 1 document');
    expect(format('labelCount', { count: 2 })).toBe('Label 2 documents');
    // Old: `${n} document(s) will have their draft labels replaced` (shown only above 0)
    expect(format('replaceHeader', { count: 1 })).toBe('1 document will have its draft labels replaced');
    expect(format('replaceHeader', { count: 2 })).toBe('2 documents will have their draft labels replaced');
    // Old: `${n} document(s) selected[ across all pages]. Paging keeps your selection.` (shown only above 0)
    expect(format('selected', { count: 1 })).toBe('1 document selected. Paging keeps your selection.');
    expect(format('selected', { count: 2 })).toBe('2 documents selected. Paging keeps your selection.');
    expect(format('selectedAcrossPages', { count: 1 })).toBe('1 document selected across all pages. Paging keeps your selection.');
    expect(format('selectedAcrossPages', { count: 2 })).toBe('2 documents selected across all pages. Paging keeps your selection.');
    expect(format('labelCount', { count: 0 })).toBe('Label 0 documents');
  });

  it('keeps the checkbox counts as the dialog printed them', () => {
    expect(format('extractAllInSet', { total: 100 })).toBe('Extract labels for every document in the set that needs them (of 100)');
    expect(format('extractAllSkipping', { count: 2, skipped: 1 })).toBe(
      'Extract labels for every document that needs them (2) — skipping 1 with existing ground truth',
    );
  });
});
