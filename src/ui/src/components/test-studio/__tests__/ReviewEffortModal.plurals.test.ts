// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The review effort dialog's plurals in English, at 0, 1 and 2. Each prints what the old
 * template printed for 0 and 2; at 1 the old "document(s)", "observation(s)" and fixed
 * "documents"/"docs" read wrongly ("1 documents", "All 1 documents get"), and the plural
 * fixes them.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';

const english = createIntl({ locale: 'en', defaultLocale: 'en' });
const catalog = en as Record<string, { defaultMessage: string }>;

const format = (name: string, values: Record<string, string | number>): string => {
  const id = `testStudio.reviewEffort.${name}`;
  expect(catalog[id], id).toBeDefined();
  return english.formatMessage({ id, defaultMessage: catalog[id].defaultMessage }, values);
};

describe('the review effort plurals in English', () => {
  it.each([0, 2])('print what the old templates printed for %i', (n) => {
    expect(format('descriptionChoose', { testSetId: 's', count: n })).toBe(
      `s · ${n} documents with draft labels · choose how much to review`,
    );
    expect(format('descriptionNoDraftsOf', { testSetId: 's', inspected: 1, setDocs: n })).toBe(
      `s · no draft labels among 1 of ${n} documents sampled`,
    );
    expect(format('descriptionNoDraftsFirst', { testSetId: 's', inspected: n })).toBe(
      `s · no draft labels among the first ${n} documents sampled`,
    );
    expect(format('ofDocuments', { count: n })).toBe(`of ${n} documents`);
    expect(format('tooltipLabel', { count: n })).toBe(`${n} documents reviewed`);
    expect(format('targetLine', { count: n })).toBe(`${n} docs → target`);
    expect(format('observationsAcross', { count: n, bins: 3 })).toBe(`${n} observations across 3 of 10 bins`);
    expect(format('sampledOf', { inspected: 1, setDocs: n })).toBe(`sampled 1 of ${n} documents`);
    expect(format('sampledFirst', { inspected: n })).toBe(`sampled the first ${n} documents`);
    expect(format('sampledOfTotal', { sampled: 1, total: n })).toBe(`sampled 1 of ${n} documents`);
    expect(format('everythingEstimate', { total: n, effort: '≈1 min' })).toBe(
      `All ${n} documents get human eyes (≈1 min). Highest confidence in the result; most effort.`,
    );
    expect(format('worstFirstEstimate', { count: 1, total: n, low: 0, high: 2 })).toBe(
      `Focus effort where the model is least sure — about 1 of ${n} documents (0–2). Highest accuracy gain per hour.`,
    );
  });

  it('says 1 in the singular, where the old text did not', () => {
    expect(format('descriptionChoose', { testSetId: 's', count: 1 })).toBe('s · 1 document with draft labels · choose how much to review');
    expect(format('ofDocuments', { count: 1 })).toBe('of 1 document');
    expect(format('tooltipLabel', { count: 1 })).toBe('1 document reviewed');
    expect(format('targetLine', { count: 1 })).toBe('1 doc → target');
    expect(format('observationsAcross', { count: 1, bins: 1 })).toBe('1 observation across 1 of 10 bins');
    expect(format('everythingEstimate', { total: 1, effort: '≈1 min' })).toBe(
      'The 1 document gets human eyes (≈1 min). Highest confidence in the result; most effort.',
    );
  });
});
