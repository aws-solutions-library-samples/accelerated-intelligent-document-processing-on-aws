// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// How a policy rule the server flagged shows on the Policy Schema tab: flagged,
// marked as reviewed, or not flagged once its text changed.
import { describe, expect, it } from 'vitest';

import { findingFor, parsePolicyRuleFindings, reviewedMark, specificityFlag, type PolicyRuleFinding } from '../utils/specificity';

const TEXT = 'Is the statement dated 10/31/2024?';
const FINDING: PolicyRuleFinding = {
  policyType: 'statement_checks',
  rule: 'dated',
  description: TEXT,
  triggers: [{ kind: 'DATE', text: '10/31/2024' }],
  reviewed: false,
  message: "Rule 'dated' may hold values from one document: 10/31/2024",
};

describe('specificityFlag', () => {
  it('flags a rule with no mark', () => {
    expect(specificityFlag(FINDING, 'dated', TEXT, undefined)).toBe('flagged');
  });

  it('reports a rule whose mark matches its name and description as reviewed', () => {
    expect(specificityFlag(FINDING, 'dated', TEXT, reviewedMark('dated', TEXT))).toBe('reviewed');
  });

  it('flags a rule again when the mark is stale or malformed', () => {
    expect(specificityFlag(FINDING, 'dated', TEXT, { name: 'renamed', description: TEXT })).toBe('flagged');
    expect(specificityFlag(FINDING, 'dated', TEXT, { name: 'dated', description: 'older text' })).toBe('flagged');
    expect(specificityFlag(FINDING, 'dated', TEXT, 'yes')).toBe('flagged');
  });

  it('does not flag a rule edited since the server checked it, or one it did not flag', () => {
    expect(specificityFlag(FINDING, 'dated', 'Is the statement dated within its period?', undefined)).toBe('none');
    expect(specificityFlag(undefined, 'dated', TEXT, undefined)).toBe('none');
  });
});

describe('parsePolicyRuleFindings and findingFor', () => {
  it('reads the response field and finds a rule by policy type and name', () => {
    const findings = parsePolicyRuleFindings(JSON.stringify({ findings: [FINDING, { rule: 7 }], error: null }));
    expect(findings).toEqual({ findings: [FINDING], error: null });
    expect(findingFor(findings, 'statement_checks', 'dated')).toEqual(FINDING);
    expect(findingFor(findings, 'other_policy', 'dated')).toBeUndefined();
    expect(findingFor(findings, 'statement_checks', null)).toBeUndefined();
  });

  it('keeps the error of a check that could not run, and reads nothing from junk', () => {
    expect(parsePolicyRuleFindings({ findings: [], error: 'CHECK_FAILED' })).toEqual({ findings: [], error: 'CHECK_FAILED' });
    expect(parsePolicyRuleFindings('{not json')).toBeNull();
    expect(parsePolicyRuleFindings(undefined)).toBeNull();
  });
});
