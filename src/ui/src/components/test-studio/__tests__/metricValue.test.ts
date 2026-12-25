// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { isMeasured, isSplitRateKey, metricText, withMeasuredValues } from '../metricValue';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const fixed = (v: number) => v.toFixed(3);

describe('metricValue', () => {
  it('reads only a finite number as measured, so 0 is measured and null is not', () => {
    expect(isMeasured(0)).toBe(true);
    expect(isMeasured(0.5)).toBe(true);
    for (const value of [null, undefined, Number.NaN, '0', '']) expect(isMeasured(value)).toBe(false);
  });

  it('formats a measured value, including a measured 0, and calls the rest Not scored', () => {
    expect(metricText(0, fixed, intl)).toBe('0.000');
    expect(metricText(0.25, fixed, intl)).toBe('0.250');
    expect(metricText(null, fixed, intl)).toBe('Not scored');
    expect(metricText(undefined, fixed, intl)).toBe('Not scored');
  });

  it('keeps a block with one measured value and drops one with none', () => {
    expect(withMeasuredValues({ precision: null, recall: 0 })).toEqual({ precision: null, recall: 0 });
    expect(withMeasuredValues({ precision: null, recall: null })).toBeNull();
    expect(withMeasuredValues({})).toBeNull();
    expect(withMeasuredValues(null)).toBeNull();
  });

  it('does not count the split counts, which are 0 on a run that scored nothing', () => {
    const unscored = { page_level_accuracy: null, split_accuracy_with_order: null, total_pages: 0, total_splits: 0 };
    expect(withMeasuredValues(unscored, isSplitRateKey)).toBeNull();
    expect(withMeasuredValues({ ...unscored, page_level_accuracy: 0 }, isSplitRateKey)).not.toBeNull();
  });
});
