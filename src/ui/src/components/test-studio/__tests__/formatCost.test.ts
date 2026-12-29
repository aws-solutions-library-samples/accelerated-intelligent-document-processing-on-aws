// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The values in here are the ones that actually appeared in the cost table on a
 * live run, not invented edge cases. Amounts read `US$` in every locale; the
 * English cases pass `'en'`, and one block checks the French rendering.
 */

import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import { asFiniteNumber, costCellLabels, formatCostUsd, formatUnitCostUsd } from '../formatCost';

// English is inline (`defaultMessage`); the marked catalog stands in for the French one, so a
// word taken from the catalog reads ⟦like this⟧.
const en = createIntl({ locale: 'en', defaultLocale: 'en' });
// markedCatalog() holds parsed messages only.
const frMarked = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: markedCatalog() as Record<string, MessageFormatElement[]>,
});

describe('formatUnitCostUsd', () => {
  it('renders a price of exactly $2.40 without floating point noise', () => {
    // Shown on a live run as '$2.39999999999999996'.
    expect(formatUnitCostUsd(2.4, 'en')).toBe('US$2.4');
    expect(formatUnitCostUsd(0.1 + 0.2, 'en')).toBe('US$0.3');
  });

  it('never falls back to scientific notation', () => {
    // '$2.4e-7' and '$6e-8', both on screen.
    expect(formatUnitCostUsd(2.4e-7, 'en')).toBe('US$0.00000024');
    expect(formatUnitCostUsd(6e-8, 'en')).toBe('US$0.00000006');
    expect(formatUnitCostUsd(1.5e-8, 'en')).toBe('US$0.000000015');
    // The guard that matters: no 'e' anywhere, at any magnitude.
    for (const exponent of [-1, -3, -6, -9, -12, -15]) {
      expect(formatUnitCostUsd(1.234 * 10 ** exponent, 'en')).not.toMatch(/e/);
    }
  });

  it('keeps significant digits on a small value rather than rounding it to zero', () => {
    expect(formatUnitCostUsd(2.4e-7, 'en')).not.toBe('US$0');
    expect(formatUnitCostUsd(2.4e-7, 'en')).not.toBe('US$0.0000');
  });

  it('handles ordinary and zero values', () => {
    expect(formatUnitCostUsd(3, 'en')).toBe('US$3');
    expect(formatUnitCostUsd(0.015, 'en')).toBe('US$0.015');
    expect(formatUnitCostUsd(0, 'en')).toBe('US$0');
  });

  it('reports a non-numeric value as N/A instead of US$NaN', () => {
    expect(formatUnitCostUsd(Number.NaN, 'en')).toBe('N/A');
    expect(formatUnitCostUsd(Number.POSITIVE_INFINITY, 'en')).toBe('N/A');
  });
});

describe('formatCostUsd', () => {
  it('uses fixed places so the money column aligns', () => {
    expect(formatCostUsd(2.4, 'en', en)).toBe('US$2.4000');
    expect(formatCostUsd(0.0123, 'en', en)).toBe('US$0.0123');
    expect(formatCostUsd(0, 'en', en)).toBe('US$0.0000');
  });

  it('extends precision rather than rounding a sub-cent cost away to US$0.0000', () => {
    expect(formatCostUsd(2.4e-7, 'en', en)).toBe('US$0.00000024');
    expect(formatCostUsd(6e-8, 'en', en)).toBe('US$0.00000006');
    expect(formatCostUsd(2.4e-7, 'en', en)).not.toBe('US$0.0000');
  });

  it('does not emit scientific notation at any magnitude', () => {
    for (const exponent of [0, -2, -5, -8, -11]) {
      expect(formatCostUsd(9.87 * 10 ** exponent, 'en', en)).not.toMatch(/e/);
    }
  });

  it('reports a non-numeric value as N/A', () => {
    expect(formatCostUsd(Number.NaN, 'en', en)).toBe('N/A');
  });
});

describe('under fr-CA', () => {
  // The symbol trails, the decimal mark is a comma and the group separator is a
  // space whose codepoint varies between ICU releases, hence `\s`.
  it('renders a unit price with the locale digits and a trailing US$', () => {
    expect(formatUnitCostUsd(2.4, 'fr-CA')).toMatch(/^2,4\sUS\$$/);
  });

  it('keeps the money column at four places', () => {
    expect(formatCostUsd(0.5, 'fr-CA', frMarked)).toMatch(/^0,5000\sUS\$$/);
  });

  it('groups thousands the French way', () => {
    expect(formatCostUsd(1234.5, 'fr-CA', frMarked)).toMatch(/^1\s234,50{3}\sUS\$$/);
  });

  it('takes the words a cell shows instead of an amount from the catalog', () => {
    expect(costCellLabels(null, 0, 'fr-CA', frMarked)).toEqual({ unitCost: '⟦Not priced⟧', estimatedCost: '⟦Not priced⟧' });
    expect(costCellLabels(2.4e-7, 0, 'fr-CA', frMarked).estimatedCost).toBe('⟦N/A⟧');
    expect(formatCostUsd(Number.NaN, 'fr-CA', frMarked)).toBe('⟦N/A⟧');
    expect(formatUnitCostUsd(Number.NaN, 'fr-CA', frMarked)).toBe('⟦N/A⟧');
  });

  it('keeps the English N/A for a caller that passes no intl', () => {
    // The document panel's metering table passes only finite prices and no intl.
    expect(formatUnitCostUsd(Number.NaN, 'fr-CA')).toBe('N/A');
  });
});

describe('asFiniteNumber', () => {
  it('accepts a number or a numeric string, since the API sends both', () => {
    expect(asFiniteNumber(2.4)).toBe(2.4);
    expect(asFiniteNumber('2.4')).toBe(2.4);
    expect(asFiniteNumber('$1,234.5')).toBe(1234.5);
  });

  it('distinguishes a genuine zero from a missing value', () => {
    // The old code used a truthiness check, so a real 0 unit cost rendered as
    // 'None' — indistinguishable from not being priced at all. The table uses that
    // distinction to decide whether a row is a count ('—') or a zero-priced
    // charge; see costCellLabels below, which consumes exactly this distinction.
    expect(asFiniteNumber(0)).toBe(0);
    expect(asFiniteNumber(undefined)).toBeNull();
    expect(asFiniteNumber(null)).toBeNull();
    expect(asFiniteNumber('')).toBeNull();
    expect(asFiniteNumber('n/a')).toBeNull();
  });
});

describe('costCellLabels', () => {
  it('labels an unpriced service as such in BOTH columns, not as free', () => {
    // The regression this exists to pin. A service with no pricing entry writes
    // SQL NULL to both unit_cost and estimated_cost; the caller's `|| 0` turns
    // the cost into 0, so a not-chargeable test written as
    // `cost === 0 && (unitCost === null || unitCost === 0)` — or simply ordered
    // before the null test — matches here and renders '—'. An unpriced service
    // then reads as a free count, which is the misreading GitHub issue #926 set
    // out to eliminate, and the run total silently understates.
    expect(costCellLabels(null, 0, 'en', en)).toEqual({ unitCost: 'Not priced', estimatedCost: 'Not priced' });
    // NULL unit cost with a non-zero cost should not exist, but if the two ever
    // disagree the unpriced label still wins: it is the honest one.
    expect(costCellLabels(null, 1.25, 'en', en)).toEqual({ unitCost: 'Not priced', estimatedCost: 'Not priced' });
  });

  it('labels a metered-but-not-chargeable row with an em dash, not US$0.0000', () => {
    // `totalTokens` and `requests` are counts that every Bedrock row meters and
    // no pricing row charges. The entry exists, so this is a real 0 rather than
    // a pricing gap, and it must not read as 'Not priced' either.
    expect(costCellLabels(0, 0, 'en', en)).toEqual({ unitCost: '—', estimatedCost: '—' });
  });

  it('formats a real charge as money in both columns', () => {
    expect(costCellLabels(2.4e-7, 0.0123, 'en', en)).toEqual({ unitCost: 'US$0.00000024', estimatedCost: 'US$0.0123' });
  });

  it('keeps a priced row priced even when its measured cost rounds to nothing', () => {
    // A priced unit whose count is 0 is charged at a known rate: the unit column
    // must still show the rate rather than collapsing to '—', so the reader can
    // tell "we know this costs $0.00000024 and used none of it" from "we do not
    // know what this costs".
    expect(costCellLabels(2.4e-7, 0, 'en', en)).toEqual({ unitCost: 'US$0.00000024', estimatedCost: 'N/A' });
  });
});
