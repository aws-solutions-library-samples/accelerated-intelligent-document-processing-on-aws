// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The run list's filter rules (runFilter.ts): wildcard text matching, numbers and dates,
 * compound filters through useCollection, and the filter's URL form.
 */

import { renderHook } from '@testing-library/react';
import { useCollection, type PropertyFilterQuery } from '@cloudscape-design/collection-hooks';
import { describe, expect, it } from 'vitest';

import {
  dateMatch,
  numberMatch,
  parseRunFilter,
  runFilteringOptions,
  runFilteringProperties,
  serializeRunFilter,
  textContains,
  textEquals,
  wildcardMatch,
  MAX_FILTER_TOKENS,
  RUN_FILTER_FIELDS,
} from '../runFilter';

describe('wildcards in text values', () => {
  it('* matches any run of characters, including none', () => {
    expect(textEquals('run-0042', 'run-0*')).toBe(true);
    expect(textEquals('run-0', 'run-0*')).toBe(true);
    expect(textEquals('xrun-0042', 'run-0*')).toBe(false);
    expect(textEquals('claims-2026-nightly', '*2026*')).toBe(true);
  });

  it('? matches exactly one character', () => {
    expect(textEquals('claims-01', 'claims-??')).toBe(true);
    expect(textEquals('claims-1', 'claims-??')).toBe(false);
    expect(textEquals('claims-001', 'claims-??')).toBe(false);
    // One character, not one UTF-16 unit.
    expect(textEquals('set-📄', 'set-?')).toBe(true);
  });

  it('matches case-insensitively', () => {
    expect(textEquals('Claims-01', 'CLAIMS-*')).toBe(true);
    expect(textContains('Nightly Regression', '*REGRESS*')).toBe(true);
  });

  it('treats every other character literally, regular expression syntax included', () => {
    expect(textEquals('v1.2', 'v1.?')).toBe(true);
    expect(textEquals('v1x2', 'v1.*')).toBe(false);
    expect(textEquals('set (copy) [2]', 'set (copy) [?]')).toBe(true);
    expect(textEquals('a+b', 'a+*')).toBe(true);
    expect(textEquals('aab', 'a+*')).toBe(false);
    expect(textEquals('cost $5 ^ {x}|y\\z', 'cost $? ^ {x}|y\\*')).toBe(true);
    expect(textEquals('[(', '[(')).toBe(true);
    expect(textContains('a[(b', '*[(*')).toBe(true);
  });

  it(': and !: look for the pattern anywhere in the value', () => {
    expect(textContains('invoices-20261203-101010', '2026??03')).toBe(true);
    expect(textContains('invoices-20261203-101010', '2026??04')).toBe(false);
  });

  it('a value without wildcards keeps the operator’s ordinary meaning', () => {
    expect(textEquals('COMPLETE', 'COMPLETE')).toBe(true);
    expect(textEquals('PARTIAL_COMPLETE', 'COMPLETE')).toBe(false);
    expect(textEquals('complete', 'COMPLETE')).toBe(false);
    expect(textContains('PARTIAL_COMPLETE', 'complete')).toBe(true);
    expect(textContains('run.1', '.')).toBe(true);
    expect(textContains('run1', '.')).toBe(false);
  });

  it('stays fast on a pattern that would make a regular expression backtrack for ever', () => {
    const pattern = `${'*a'.repeat(25)}*b`;
    const value = 'a'.repeat(500);
    const started = performance.now();
    expect(wildcardMatch(pattern, value)).toBe(false);
    expect(textContains(value, pattern)).toBe(false);
    expect(performance.now() - started).toBeLessThan(500);
  });

  it('reads a missing value as empty text', () => {
    expect(textEquals(null, '')).toBe(true);
    expect(textEquals(undefined, '*')).toBe(true);
    expect(textEquals(null, '?')).toBe(false);
    expect(textContains(null, 'x')).toBe(false);
    expect(textContains('anything', '')).toBe(true);
  });
});

describe('numbers and dates', () => {
  it('compares numbers, and a missing or unreadable one matches nothing', () => {
    expect(numberMatch('>')(12, '10')).toBe(true);
    expect(numberMatch('<=')(10, '10')).toBe(true);
    expect(numberMatch('!=')(10, '10')).toBe(false);
    expect(numberMatch('=')(10, 'ten')).toBe(false);
    expect(numberMatch('!=')(10, 'ten')).toBe(false);
    expect(numberMatch('=')(null, '0')).toBe(false);
    expect(numberMatch('=')(0, '')).toBe(false);
  });

  it('compares the day a run was created, in the browser’s time zone', () => {
    // A local-time timestamp, so the test holds in any time zone.
    const noonOnTheThird = new Date(2026, 11, 3, 12, 0, 0).toISOString();
    expect(dateMatch('=')(noonOnTheThird, '2026-12-03')).toBe(true);
    expect(dateMatch('=')(noonOnTheThird, '2026/12/03')).toBe(true);
    expect(dateMatch('<')(noonOnTheThird, '2026-12-04')).toBe(true);
    expect(dateMatch('>=')(noonOnTheThird, '2026-12-04')).toBe(false);
    expect(dateMatch('!=')(noonOnTheThird, '2026-12-02')).toBe(true);
    expect(dateMatch('=')(null, '2026-12-03')).toBe(false);
    expect(dateMatch('=')(noonOnTheThird, 'yesterday')).toBe(false);
  });
});

// ---------------------------------------------------------------------------
// Compound filters, applied by useCollection as the list applies them
// ---------------------------------------------------------------------------

const RUNS = [
  {
    testRunId: 'claims-20261201-090000',
    testSetName: 'claims',
    configVersion: 'claims-01',
    status: 'COMPLETE',
    context: 'nightly',
    filesCount: 20,
  },
  {
    testRunId: 'claims-20261202-090000',
    testSetName: 'claims',
    configVersion: 'claims-02',
    status: 'FAILED',
    context: 'nightly',
    filesCount: 20,
  },
  {
    testRunId: 'invoices-20261202-100000',
    testSetName: 'invoices',
    configVersion: 'invoices-a',
    status: 'COMPLETE',
    context: '',
    filesCount: 5,
  },
  {
    testRunId: 'invoices-20261203-100000',
    testSetName: 'invoices',
    configVersion: 'claims-01',
    status: 'RUNNING',
    context: 'try (v2)',
    filesCount: 50,
  },
];

const properties = runFilteringProperties(
  {
    properties: Object.fromEntries(Object.keys(RUN_FILTER_FIELDS).map((key) => [key, key])) as never,
    valuesOf: (label) => `${label} values`,
  },
  () => null,
);

const filtered = (query: PropertyFilterQuery): string[] => {
  const { result } = renderHook(() => useCollection(RUNS, { propertyFiltering: { filteringProperties: properties, defaultQuery: query } }));
  return result.current.items.map((run) => run.testRunId);
};

const token = (propertyKey: string | undefined, operator: string, value: string) =>
  propertyKey ? { propertyKey, operator, value } : { operator, value };

describe('compound filters', () => {
  it('and: every token must match', () => {
    expect(
      filtered({
        operation: 'and',
        tokens: [],
        tokenGroups: [token('configVersion', '=', 'claims-??'), token('status', '=', 'COMPLETE')],
      }),
    ).toEqual(['claims-20261201-090000']);
  });

  it('or: any token may match', () => {
    expect(
      filtered({
        operation: 'or',
        tokens: [],
        tokenGroups: [token('status', '=', 'FAILED'), token('filesCount', '>', '40')],
      }),
    ).toEqual(['claims-20261202-090000', 'invoices-20261203-100000']);
  });

  it('a group nests one operation inside the other', () => {
    expect(
      filtered({
        operation: 'and',
        tokens: [],
        tokenGroups: [
          token('testRunId', '=', 'invoices-*'),
          { operation: 'or', tokens: [token('status', '=', 'COMPLETE'), token('context', ':', '(v?)')] },
        ],
      }),
    ).toEqual(['invoices-20261202-100000', 'invoices-20261203-100000']);
  });

  it('free text searches every text field, with wildcards', () => {
    expect(filtered({ operation: 'and', tokens: [], tokenGroups: [token(undefined, ':', 'nightly')] })).toEqual([
      'claims-20261201-090000',
      'claims-20261202-090000',
    ]);
    expect(filtered({ operation: 'and', tokens: [], tokenGroups: [token(undefined, ':', 'claims-0?')] })).toEqual([
      'claims-20261201-090000',
      'claims-20261202-090000',
      'invoices-20261203-100000',
    ]);
    expect(filtered({ operation: 'and', tokens: [], tokenGroups: [token(undefined, '!:', 'claims')] })).toEqual([
      'invoices-20261202-100000',
    ]);
  });

  it('negations: != and !: keep the rows that do not match', () => {
    expect(
      filtered({
        operation: 'and',
        tokens: [],
        tokenGroups: [token('testSetName', '!=', 'claims'), token('context', '!:', '*v2*')],
      }),
    ).toEqual(['invoices-20261202-100000']);
  });

  it('suggests the values of the few-valued fields only', () => {
    const options = runFilteringOptions(RUNS);
    expect(new Set(options.map((option) => option.propertyKey))).toEqual(new Set(['status', 'configVersion', 'testSetName']));
    expect(options.filter((option) => option.propertyKey === 'configVersion').map((option) => option.value)).toEqual([
      'claims-01',
      'claims-02',
      'invoices-a',
    ]);
  });

  it('orders labelled values by the label shown, collated, and keeps the value for filtering', () => {
    const runs = ['COMPLETE', 'FAILED', 'ABORTED'].map((status) => ({ status }));
    const french: Record<string, string> = { COMPLETE: 'TERMINÉE', FAILED: 'ÉCHEC', ABORTED: 'INTERROMPUE' };
    const options = runFilteringOptions(runs, { status: (value) => french[value] }, 'fr-CA');
    // By the stored code this would be ABORTED, COMPLETE, FAILED; by UTF-16 code unit, ÉCHEC would come last.
    expect(options.map((option) => [option.value, option.label])).toEqual([
      ['FAILED', 'ÉCHEC'],
      ['ABORTED', 'INTERROMPUE'],
      ['COMPLETE', 'TERMINÉE'],
    ]);
  });

  it('collates for the locale it is given', () => {
    const runs = [{ testSetName: 'zeta' }, { testSetName: 'äpple' }];
    const names = (locale: string) =>
      runFilteringOptions(runs, {}, locale)
        .filter((option) => option.propertyKey === 'testSetName')
        .map((option) => option.value);
    // Swedish sorts ä after z; English sorts it with a.
    expect(names('sv')).toEqual(['zeta', 'äpple']);
    expect(names('en')).toEqual(['äpple', 'zeta']);
  });
});

// ---------------------------------------------------------------------------
// The URL form
// ---------------------------------------------------------------------------

describe('the filter in the URL', () => {
  const query: PropertyFilterQuery = {
    operation: 'or',
    tokens: [],
    tokenGroups: [
      token('testRunId', '=', 'run-0*'),
      { operation: 'and', tokens: [token('createdAt', '>=', '2026-12-01'), token(undefined, ':', 'nightly')] },
    ],
  };

  it('round-trips', () => {
    const raw = serializeRunFilter(query);
    expect(parseRunFilter(raw)).toEqual(query);
    expect(serializeRunFilter(parseRunFilter(raw)!)).toBe(raw);
  });

  it('keeps a date filter applied before a date was picked, which matches nothing', () => {
    const unfinished: PropertyFilterQuery = {
      operation: 'and',
      tokens: [],
      tokenGroups: [{ propertyKey: 'createdAt', operator: '>', value: null }],
    };
    expect(parseRunFilter(serializeRunFilter(unfinished))).toEqual(unfinished);
    expect(filtered(unfinished)).toEqual([]);
  });

  it('writes nothing for no filter', () => {
    expect(serializeRunFilter({ operation: 'and', tokens: [], tokenGroups: [] })).toBe('');
    expect(serializeRunFilter({ operation: 'and', tokens: [] })).toBe('');
  });

  it('writes a filter without groups as one', () => {
    expect(parseRunFilter(serializeRunFilter({ operation: 'and', tokens: [token('status', '=', 'FAILED')] }))).toEqual({
      operation: 'and',
      tokens: [],
      tokenGroups: [token('status', '=', 'FAILED')],
    });
  });

  it.each([
    ['not JSON', '{oops'],
    ['not an object', '[1,2]'],
    ['an unknown operation', JSON.stringify({ operation: 'xor', tokenGroups: [token('status', '=', 'A')] })],
    ['no tokens', JSON.stringify({ operation: 'and', tokenGroups: [] })],
    ['an unknown field', JSON.stringify({ operation: 'and', tokenGroups: [token('accuracy', '>', '0.9')] })],
    ['an operator the field does not take', JSON.stringify({ operation: 'and', tokenGroups: [token('filesCount', ':', '2')] })],
    ['a free-text operator other than : or !:', JSON.stringify({ operation: 'and', tokenGroups: [token(undefined, '=', 'x')] })],
    ['a value that is not text', JSON.stringify({ operation: 'and', tokenGroups: [{ propertyKey: 'status', operator: '=', value: 3 }] })],
    ['a date that is not a date', JSON.stringify({ operation: 'and', tokenGroups: [token('createdAt', '>', 'soon')] })],
    [
      'a group inside a group',
      JSON.stringify({
        operation: 'and',
        tokenGroups: [{ operation: 'or', tokens: [{ operation: 'and', tokens: [token('status', '=', 'A')] }] }],
      }),
    ],
    ['an inherited property name', JSON.stringify({ operation: 'and', tokenGroups: [token('toString', '=', 'x')] })],
    ['a value far too long', JSON.stringify({ operation: 'and', tokenGroups: [token('context', ':', 'x'.repeat(501))] })],
  ])('ignores a filter with %s', (_, raw) => {
    expect(parseRunFilter(raw)).toBeNull();
  });

  it('ignores a filter with more tokens in all than the cap, however they are grouped', () => {
    const group = (n: number) => ({ operation: 'or', tokens: Array.from({ length: n }, (_, i) => token('testRunId', '=', `run-${i}`)) });
    // Every group is small; together they pass the cap.
    const grouped = { operation: 'and', tokenGroups: Array.from({ length: 6 }, () => group(10)) };
    expect(parseRunFilter(JSON.stringify(grouped))).toBeNull();
    const mixed = { operation: 'and', tokenGroups: [group(MAX_FILTER_TOKENS), token('status', '=', 'A')] };
    expect(parseRunFilter(JSON.stringify(mixed))).toBeNull();
  });

  it('reads a filter of exactly the cap, split across groups', () => {
    const group = (n: number) => ({ operation: 'or', tokens: Array.from({ length: n }, (_, i) => token('testRunId', '=', `run-${i}`)) });
    const raw = { operation: 'and', tokenGroups: [group(MAX_FILTER_TOKENS - 10), group(9), token('status', '=', 'A')] };
    expect(parseRunFilter(JSON.stringify(raw))?.tokenGroups).toHaveLength(3);
  });

  it('ignores an absent filter', () => {
    expect(parseRunFilter(null)).toBeNull();
    expect(parseRunFilter('')).toBeNull();
  });
});
