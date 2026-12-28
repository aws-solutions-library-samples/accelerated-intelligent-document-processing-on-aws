// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Reading a Policy Discovery job's structured warnings (the job's `warnings`
// attribute, a JSON string): malformed entries are dropped, never thrown on.
import { describe, expect, it } from 'vitest';

import { hasSampleInput, parseDiscoveryWarnings } from '../discovery-warnings';

const SAMPLE = { code: 'SAMPLE_INPUT', message: 'The uploaded document looks like a sample.' };
const RULE = {
  code: 'DOCUMENT_SPECIFIC_RULE',
  rule: 'balance_matches',
  text: '$5,657.47',
  message: "Rule 'balance_matches' may hold values from one document: $5,657.47",
};

describe('parseDiscoveryWarnings', () => {
  it('reads a JSON string and an array alike', () => {
    expect(parseDiscoveryWarnings(JSON.stringify([SAMPLE, RULE]))).toEqual([{ ...SAMPLE, rule: undefined, text: undefined }, RULE]);
    expect(parseDiscoveryWarnings([RULE])).toEqual([RULE]);
  });

  it('returns nothing for a missing, empty or unparseable value', () => {
    for (const raw of [undefined, null, '', '   ', '{not json', '{"code":"SAMPLE_INPUT"}', 42]) {
      expect(parseDiscoveryWarnings(raw)).toEqual([]);
    }
  });

  it('drops entries with an unknown code, no message or the wrong shape', () => {
    const raw = [SAMPLE, { code: 'OTHER', message: 'x' }, { code: 'SAMPLE_INPUT' }, 'text', null, { ...RULE, rule: 7 }];
    expect(parseDiscoveryWarnings(raw)).toEqual([
      { ...SAMPLE, rule: undefined, text: undefined },
      { ...RULE, rule: undefined },
    ]);
  });

  it('tells a sample upload apart', () => {
    expect(hasSampleInput(parseDiscoveryWarnings([RULE]))).toBe(false);
    expect(hasSampleInput(parseDiscoveryWarnings([SAMPLE, RULE]))).toBe(true);
  });
});
