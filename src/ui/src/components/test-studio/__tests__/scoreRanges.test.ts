// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A score range's label on the results page (its chart's axis and tooltip, and the dialog a bar opens): the bounds
 * with the UI's decimals, « 0,3-0,4 » in French (Canada) beside the « 0,378 » scores, and "0.3-0.4" in English as
 * before (review round 3, S4).
 */
import { describe, expect, it } from 'vitest';

import { scoreRangeLabel } from '../scoreRanges';

describe('scoreRangeLabel', () => {
  it('writes the bounds with French decimals in French (Canada)', () => {
    expect(scoreRangeLabel('0.3-0.4', 'fr-CA')).toBe('0,3-0,4');
    expect(scoreRangeLabel('0.0-0.1', 'fr-CA')).toBe('0,0-0,1');
    expect(scoreRangeLabel('0.9-1.0', 'fr-CA')).toBe('0,9-1,0');
  });

  it('keeps the English labels as they were', () => {
    for (const key of ['0.0-0.1', '0.3-0.4', '0.9-1.0']) expect(scoreRangeLabel(key, 'en')).toBe(key);
  });

  it('gives no label for no range', () => {
    expect(scoreRangeLabel('', 'fr-CA')).toBe('');
  });
});
