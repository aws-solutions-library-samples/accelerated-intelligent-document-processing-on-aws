// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import yaml from 'js-yaml';
import { describe, it, expect } from 'vitest';

import { toPricingLookup } from '../../pricing-layout/price-format';
import { calculateTotalCosts, meteringCount, priceMetering } from '../metering-cost';
import type { NonChargeableUnits, PricingLookup } from '../pricing';

const SONNET = 'us.anthropic.claude-sonnet-4-5-20250929-v1:0';
const NOVA = 'us.amazon.nova-2-lite-v1:0';

const PRICING: PricingLookup = {
  [`bedrock/${SONNET}`]: {
    inputTokens: 3e-6,
    outputTokens: 1.5e-5,
    cacheReadInputTokens: 3e-7,
    cacheWriteInputTokens: 3.75e-6,
  },
  [`bedrock/${NOVA}`]: {
    inputTokens: 3e-7,
    outputTokens: 2.5e-6,
  },
  'textract/detect_document_text': {
    pages: 0.0015,
  },
};

const STORED_WITH_CACHE_DETAILS: Record<string, Record<string, unknown>> = {
  'OCR/textract/detect_document_text': { pages: 4 },
  [`Extraction/bedrock/${SONNET}`]: {
    inputTokens: 40000,
    outputTokens: 4000,
    totalTokens: 44000,
    cacheReadInputTokens: 30000,
    cacheWriteInputTokens: 8000,
    cacheDetails: [{ ttl: '5m', inputTokens: 8000 }],
    requests: 4,
  },
  [`Extraction/bedrock/${NOVA}`]: {
    inputTokens: 10000,
    outputTokens: 600,
    requests: 1,
  },
};

// What the `getPricing` resolver reports for these two Bedrock keys, transcribed
// by hand from the declarations in `idp_common.metering_units`. Neither
// `totalTokens` nor `requests` is a billing dimension of Bedrock model
// inference; the Textract entry declares nothing, which is why it is absent.
const DECLARED: NonChargeableUnits = {
  [`bedrock/${SONNET}`]: ['requests', 'totalTokens'],
  [`bedrock/${NOVA}`]: ['requests', 'totalTokens'],
};

const EXPECTED_ROW_COSTS: Array<[string, string, number]> = [
  ['OCR', 'pages', 0.006],
  ['Extraction', 'inputTokens', 0.12],
  ['Extraction', 'outputTokens', 0.06],
  ['Extraction', 'totalTokens', 0],
  ['Extraction', 'cacheReadInputTokens', 0.009],
  ['Extraction', 'cacheWriteInputTokens', 0.03],
  ['Extraction', 'requests', 0],
  ['Extraction', 'inputTokens', 0.003],
  ['Extraction', 'outputTokens', 0.0015],
  ['Extraction', 'requests', 0],
];

describe('meteringCount', () => {
  it('reads a finite number, or a string holding one, as a count', () => {
    expect(meteringCount(0)).toBe(0);
    expect(meteringCount(4)).toBe(4);
    expect(meteringCount(0.5)).toBe(0.5);
    expect(meteringCount('1200')).toBe(1200);
    expect(meteringCount(' 7 ')).toBe(7);
  });

  it('reads nothing else as a count', () => {
    for (const notACount of [
      [{ ttl: '5m', inputTokens: 8000 }],
      [8000],
      [],
      { ttl: '5m', inputTokens: 8000 },
      {},
      true,
      false,
      null,
      undefined,
      '',
      '   ',
      'n/a',
      Number.NaN,
      Number.POSITIVE_INFINITY,
      Number.NEGATIVE_INFINITY,
    ]) {
      expect(meteringCount(notACount)).toBeNull();
    }
  });
});

describe('priceMetering', () => {
  it('gives a structured member such as cacheDetails no row', () => {
    const { rows } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED);
    expect(rows.map((row) => row.unit)).not.toContain('cacheDetails');
    expect(rows.map((row) => [row.context, row.unit])).toEqual(EXPECTED_ROW_COSTS.map(([context, unit]) => [context, unit]));
  });

  it('keeps every figure finite when a stored member is not a count', () => {
    const { rows, contextTotals, totalCost } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED);
    for (const row of rows) {
      expect(Number.isFinite(row.value)).toBe(true);
      expect(Number.isFinite(row.cost)).toBe(true);
      expect(row.unitPrice === null || Number.isFinite(row.unitPrice)).toBe(true);
    }
    expect(Object.values(contextTotals).every(Number.isFinite)).toBe(true);
    expect(Number.isFinite(totalCost)).toBe(true);
  });

  it('prices each numeric member at its own rate', () => {
    const { rows } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED);
    expect(rows).toHaveLength(EXPECTED_ROW_COSTS.length);
    rows.forEach((row, index) => {
      expect(row.cost).toBeCloseTo(EXPECTED_ROW_COSTS[index][2], 12);
    });
  });

  it('sums every numeric row of a context into its subtotal, including the rows before a member that is not a count', () => {
    const { contextTotals } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED);
    expect(contextTotals.OCR).toBeCloseTo(0.006, 12);
    expect(contextTotals.Extraction).toBeCloseTo(0.2235, 12);
    expect(contextTotals.Extraction).not.toBeCloseTo(0.0045, 6);
  });

  // The context is the first part of a stored metering key, so it is data. A
  // context named after an `Object.prototype` key must be summed like any other:
  // on a plain object, `contextTotals[name] ?? 0` starts from the inherited member
  // and the subtotal becomes a string (`constructor`, `toString`) or is lost
  // (`__proto__`, whose assignment of a string is ignored).
  it.each(['__proto__', 'constructor', 'toString', 'hasOwnProperty'])('sums a context named %s into its own subtotal', (context) => {
    const { contextTotals, totalCost } = priceMetering(
      { [`${context}/textract/detect_document_text`]: { pages: 4 }, 'OCR/textract/detect_document_text': { pages: 2 } },
      PRICING,
      DECLARED,
    );
    expect(Object.keys(contextTotals)).toEqual([context, 'OCR']);
    expect(Object.prototype.hasOwnProperty.call(contextTotals, context)).toBe(true);
    expect(contextTotals[context]).toBeCloseTo(0.006, 12);
    expect(contextTotals.OCR).toBeCloseTo(0.003, 12);
    expect(totalCost).toBeCloseTo(0.009, 12);
  });

  it('totals the subtotals', () => {
    const { contextTotals, totalCost } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED);
    expect(totalCost).toBeCloseTo(0.2295, 12);
    expect(totalCost).toBeCloseTo(contextTotals.OCR + contextTotals.Extraction, 12);
  });

  it('reads a declared free unit as $0.00 and an undeclared omitted unit as unpriced', () => {
    // THE #1406 ASSERTION. The row for `totalTokens` is $0.00 — the backend
    // declares it non-chargeable on Bedrock — and the row for `cacheReadInputTokens`
    // on an entry that prices neither cache unit is unpriced, which is the same
    // answer the reporting table records (`unit_cost IS NULL`). The old file
    // answered 0 for both and understated.
    const partial: PricingLookup = {
      [`bedrock/${SONNET}`]: { inputTokens: 3e-6, outputTokens: 1.5e-5 },
    };
    const metered: Record<string, Record<string, unknown>> = {
      [`Extraction/bedrock/${SONNET}`]: {
        inputTokens: 10,
        outputTokens: 2,
        totalTokens: 12,
        cacheReadInputTokens: 500,
      },
    };
    const { rows, contextTotals, totalCost } = priceMetering(metered, partial, DECLARED);
    const named = Object.fromEntries(rows.map((row) => [row.unit, row]));
    expect(named.totalTokens.unitPrice).toBe(0);
    expect(named.totalTokens.cost).toBe(0);
    expect(named.cacheReadInputTokens.unitPrice).toBeNull();
    expect(named.cacheReadInputTokens.cost).toBe(0);
    // The unpriced row is left out of the total; the declared row contributes 0.
    expect(totalCost).toBeCloseTo(10 * 3e-6 + 2 * 1.5e-5, 12);
    expect(contextTotals.Extraction).toBeCloseTo(totalCost, 12);
  });

  it('reads every omitted unit as unpriced when the declarations are absent', () => {
    // An older deployment's resolver sends no `nonChargeableUnits`, so the
    // parser hands us `{}`. The panel must then show the gap on every row the
    // declarations would have made free, rather than carrying a TypeScript copy
    // of the register and disagreeing silently with it.
    const { rows } = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, {});
    const totals = Object.fromEntries(rows.map((row) => [`${row.serviceApi}/${row.unit}`, row]));
    expect(totals[`bedrock/${SONNET}/totalTokens`].unitPrice).toBeNull();
    expect(totals[`bedrock/${SONNET}/requests`].unitPrice).toBeNull();
  });

  it('keeps a member no pricing entry covers as an unpriced row that adds nothing', () => {
    const { rows, contextTotals, totalCost } = priceMetering(
      { 'Summarization/bedrock/not.in.the.table': { inputTokens: 500 }, 'OCR/textract/detect_document_text': { pages: 2 } },
      PRICING,
    );
    expect(rows).toEqual([
      { context: 'Summarization', serviceApi: 'bedrock/not.in.the.table', unit: 'inputTokens', value: 500, unitPrice: null, cost: 0 },
      { context: 'OCR', serviceApi: 'textract/detect_document_text', unit: 'pages', value: 2, unitPrice: 0.0015, cost: 0.003 },
    ]);
    expect(contextTotals).toEqual({ OCR: 0.003 });
    expect(totalCost).toBe(0.003);
  });

  it('treats a unit price that is not a finite number as unpriced', () => {
    const { rows, totalCost } = priceMetering(
      { 'OCR/textract/analyze_document': { pages: 3 }, 'OCR/textract/analyze_expense': { pages: 3 } },
      { 'textract/analyze_document': { pages: Number.NaN }, 'textract/analyze_expense': { pages: Number.POSITIVE_INFINITY } },
    );
    expect(rows.map((row) => row.unitPrice)).toEqual([null, null]);
    expect(totalCost).toBe(0);
  });

  it('skips an entry that is not a map of unit to count', () => {
    const { rows, totalCost } = priceMetering(
      {
        'OCR/textract/a': null,
        'OCR/textract/b': 12,
        'OCR/textract/c': 'pages',
        'OCR/textract/d': [4],
        'OCR/textract/detect_document_text': { pages: 2 },
      },
      PRICING,
    );
    expect(rows.map((row) => row.serviceApi)).toEqual(['textract/detect_document_text']);
    expect(totalCost).toBeCloseTo(0.003, 12);
  });

  it('reads a key with fewer than three parts as having no context', () => {
    const { rows } = priceMetering({ 'textract/detect_document_text': { pages: 1 } }, PRICING);
    expect(rows).toEqual([
      { context: '', serviceApi: 'textract/detect_document_text', unit: 'pages', value: 1, unitPrice: 0.0015, cost: 0.0015 },
    ]);
  });
});

describe('the total does not depend on the declarations', () => {
  it('is the same with declarations, without them, and with implausible ones', () => {
    // Scope-correct note on an easily-mistaken parameter. Declarations only
    // decide whether an omitted unit is $0.00 or unpriced, and both contribute
    // 0 to a total — a $0.00 row by its rate, an unpriced row by being left
    // out — so a change in the declarations cannot change what the document
    // costs. Passing them to `calculateTotalCosts` would be an argument whose
    // presence no result could reveal, which is why that function takes no such
    // argument; this is the test that pins the equivalence rather than the
    // signature.
    const withDeclared = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED).totalCost;
    const withNone = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, {}).totalCost;
    const withEveryUnit = priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, {
      [`bedrock/${SONNET}`]: ['requests', 'totalTokens', 'cacheReadInputTokens', 'cacheWriteInputTokens'],
      [`bedrock/${NOVA}`]: ['requests', 'totalTokens', 'cacheReadInputTokens', 'cacheWriteInputTokens'],
      'textract/detect_document_text': ['inputTokens', 'outputTokens'],
    }).totalCost;
    expect(withDeclared).toBeCloseTo(withNone, 12);
    expect(withDeclared).toBeCloseTo(withEveryUnit, 12);
    expect(calculateTotalCosts(STORED_WITH_CACHE_DETAILS, 4, PRICING).totalCost).toBeCloseTo(withDeclared, 12);
  });
});

describe('calculateTotalCosts', () => {
  it('reports the table total and divides it by the page count', () => {
    const { totalCost, costPerPage } = calculateTotalCosts(STORED_WITH_CACHE_DETAILS, 4, PRICING);
    expect(totalCost).toBeCloseTo(0.2295, 12);
    expect(totalCost).toBe(priceMetering(STORED_WITH_CACHE_DETAILS, PRICING, DECLARED).totalCost);
    expect(costPerPage).toBeCloseTo(0.057375, 12);
  });

  it('is zero without metering or pricing, and divides by one without a page count', () => {
    expect(calculateTotalCosts(null, 4, PRICING)).toEqual({ totalCost: 0, costPerPage: 0 });
    expect(calculateTotalCosts(STORED_WITH_CACHE_DETAILS, 4, null)).toEqual({ totalCost: 0, costPerPage: 0 });
    expect(calculateTotalCosts(STORED_WITH_CACHE_DETAILS, undefined, PRICING).costPerPage).toBeCloseTo(0.2295, 12);
    expect(calculateTotalCosts(STORED_WITH_CACHE_DETAILS, 0, PRICING).costPerPage).toBeCloseTo(0.2295, 12);
  });
});

describe('an entry whose every price is invalid', () => {
  // The same table as test_an_entry_whose_every_price_is_invalid_still_matches in
  // lib/idp_common_pkg/tests/unit/reporting/test_config_pricing.py, which pins the
  // cost report to this answer: the entry still matches, so its unit is unpriced,
  // and the shorter key is not used.
  it.each(['0x10', 'nan', '1_000', ''])('leaves the unit unpriced for %j', (invalidPrice) => {
    const lookup = toPricingLookup({
      pricing: [
        { name: 'lambda_hook/GENAIIDP-hook', units: [{ name: 'pages', price: invalidPrice }] },
        { name: 'GENAIIDP-hook', units: [{ name: 'pages', price: '0.01' }] },
      ],
    });
    expect(lookup).not.toBeNull();
    const { rows } = priceMetering({ 'Hook/lambda_hook/GENAIIDP-hook': { pages: 3 }, 'GENAIIDP-hook': { pages: 3 } }, lookup ?? {});
    expect(rows.map((r) => [r.serviceApi, r.unitPrice])).toEqual([
      ['lambda_hook/GENAIIDP-hook', null],
      // Non-vacuity: the shorter key is live.
      ['GENAIIDP-hook', 0.01],
    ]);
  });
});

describe('a unit listed with an invalid price', () => {
  // The same two cases as lib/idp_common_pkg/tests/unit/reporting/
  // test_invalid_price_is_unpriced.py (#1964). Left out of the lookup, the unit
  // read as unlisted, and an unlisted unit is 0 when the backend declares it free
  // or its count is 0 — so a price the user wrote and nobody could read showed
  // as $0.00. The entry is a shipped one from config_library/pricing.yaml.
  const shipped = (
    yaml.load(readFileSync(resolve(__dirname, '../../../../../../config_library/pricing.yaml'), 'utf-8')) as {
      pricing: { name: string; units: { name: string; price: string }[] }[];
    }
  ).pricing;
  const entry = shipped.find((e) => e.name.startsWith('bedrock/') && e.units.length > 1);
  if (!entry) throw new Error('no shipped bedrock entry with two units');
  const withPrice = (unit: string, price: string) => ({
    pricing: [{ name: entry.name, units: [...entry.units.filter((u) => u.name !== unit), { name: unit, price }] }],
  });
  const meteringKey = `Extraction/${entry.name}`;

  it.each(['0x10', 'nan', '1_000', ''])('is unpriced on a unit the backend declares free, for %j', (invalidPrice) => {
    // `totalTokens` is what the getPricing response declares free for a bedrock key.
    const declared: NonChargeableUnits = { [entry.name]: ['totalTokens'] };
    const unlisted = toPricingLookup({ pricing: [entry] }) ?? {};
    expect(priceMetering({ [meteringKey]: { totalTokens: 5 } }, unlisted, declared).rows[0].unitPrice).toBe(0);

    const lookup = toPricingLookup(withPrice('totalTokens', invalidPrice)) ?? {};
    expect(priceMetering({ [meteringKey]: { totalTokens: 5 } }, lookup, declared).rows[0].unitPrice).toBeNull();
  });

  it.each(['0x10', 'nan', '1_000', ''])('is unpriced with a count of 0, for %j', (invalidPrice) => {
    const unit = entry.units[0].name;
    const unlisted = toPricingLookup({ pricing: [{ name: entry.name, units: entry.units.slice(1) }] }) ?? {};
    expect(priceMetering({ [meteringKey]: { [unit]: 0 } }, unlisted).rows[0].unitPrice).toBe(0);

    const lookup = toPricingLookup(withPrice(unit, invalidPrice)) ?? {};
    const { rows } = priceMetering({ [meteringKey]: { [unit]: 0, [entry.units[1].name]: 10 } }, lookup);
    expect(rows.map((r) => [r.unit, r.unitPrice])).toEqual([
      [unit, null],
      // Non-vacuity: the entry's other unit still prices.
      [entry.units[1].name, Number(entry.units[1].price)],
    ]);
  });
});

describe('a repeated pricing entry name', () => {
  // The same tables as TestRepeatedPricingName in
  // lib/idp_common_pkg/tests/unit/lambdas/test_data_mart_rollup.py (#1964). The
  // cost reports combine same-named entries, a later row winning for a unit both
  // list; this lookup kept only the last entry, so a unit only the first listed
  // showed as unpriced here and priced in the reports.
  const shipped = (
    yaml.load(readFileSync(resolve(__dirname, '../../../../../../config_library/pricing.yaml'), 'utf-8')) as {
      pricing: { name: string; units: { name: string; price: string }[] }[];
    }
  ).pricing;
  const entry = shipped.find(
    (e) => e.name.startsWith('bedrock/') && ['inputTokens', 'outputTokens'].every((n) => e.units.some((u) => u.name === n)),
  );
  if (!entry) throw new Error('no shipped bedrock entry with input and output tokens');
  const rate = (name: string) => Number(entry.units.find((u) => u.name === name)?.price);
  const relisted = entry.units.find((u) => u.name === 'outputTokens')!;
  const metering = { [`Extraction/${entry.name}`]: { inputTokens: 1000, outputTokens: 200 } };
  const unitPrices = (pricing: unknown) =>
    Object.fromEntries(priceMetering(metering, toPricingLookup(pricing) ?? {}).rows.map((r) => [r.unit, r.unitPrice]));

  it('combines the entries, the later row winning for a unit both list', () => {
    const first = { name: entry.name, units: entry.units.map((u) => (u.name === 'outputTokens' ? { ...u, price: '9.0' } : u)) };
    expect(unitPrices({ pricing: [first, { name: entry.name, units: [relisted] }] })).toEqual({
      inputTokens: rate('inputTokens'),
      outputTokens: rate('outputTokens'),
    });
  });

  it('leaves a unit unpriced when the later row lists it with an invalid price', () => {
    expect(unitPrices({ pricing: [entry, { name: entry.name, units: [{ ...relisted, price: '0x10' }] }] })).toEqual({
      inputTokens: rate('inputTokens'),
      outputTokens: null,
    });
  });

  it('does not read a name that matches an object property as an entry', () => {
    expect(toPricingLookup({ pricing: [{ name: 'constructor', units: [{ name: 'pages', price: '0.01' }] }] })).toEqual({
      constructor: { pages: 0.01 },
    });
  });
});
