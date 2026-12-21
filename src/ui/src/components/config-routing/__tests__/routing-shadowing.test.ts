// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A routing table is first-hit, so a rule an earlier enabled rule always wins over can
 * never match. These cases pin when the tab says so.
 */

import { describe, expect, it } from 'vitest';

import { shadowedRules } from '../routing-shadowing';
import type { RoutingCondition, RoutingRule } from '../routing-types';

const condition = (input: string, test: string, path = '', aggregate = 'any'): RoutingCondition => ({ input, path, aggregate, test });
const rule = (id: string, conditions: RoutingCondition[], enabled = true): RoutingRule => ({
  id,
  label: id,
  enabled,
  conditions,
  actions: [{ type: 'review_queue', queue: 'default' }],
  reason: '',
});

const ALERTS = condition('confidence_alert_count', '> 0');
const INVOICE = condition('document_class', '"Invoice"');

describe('shadowedRules', () => {
  it('reports a rule whose conditions include all of an earlier rule', () => {
    expect(shadowedRules([rule('a', [ALERTS]), rule('b', [INVOICE, ALERTS])])).toEqual([{ ruleId: 'b', shadowedBy: 'a' }]);
  });

  it('reports a rule with the same conditions as an earlier one, in any order', () => {
    expect(shadowedRules([rule('a', [ALERTS, INVOICE]), rule('b', [INVOICE, ALERTS])])).toEqual([{ ruleId: 'b', shadowedBy: 'a' }]);
  });

  it('does not report a rule that asks for less than the earlier one', () => {
    expect(shadowedRules([rule('a', [ALERTS, INVOICE]), rule('b', [ALERTS])])).toEqual([]);
  });

  it('does not report rules with different conditions', () => {
    expect(shadowedRules([rule('a', [ALERTS]), rule('b', [INVOICE])])).toEqual([]);
  });

  it('lets a disabled earlier rule shadow nothing', () => {
    expect(shadowedRules([rule('a', [ALERTS], false), rule('b', [ALERTS])])).toEqual([]);
  });

  it('does not report a disabled rule: it does not run', () => {
    expect(shadowedRules([rule('a', [ALERTS]), rule('b', [ALERTS], false)])).toEqual([]);
  });

  it('reports every rule after one with no conditions', () => {
    expect(shadowedRules([rule('all', []), rule('b', [ALERTS]), rule('c', [])])).toEqual([
      { ruleId: 'b', shadowedBy: 'all' },
      { ruleId: 'c', shadowedBy: 'all' },
    ]);
  });

  it('names the first rule that wins', () => {
    expect(shadowedRules([rule('a', [ALERTS]), rule('b', [ALERTS]), rule('c', [ALERTS])])).toEqual([
      { ruleId: 'b', shadowedBy: 'a' },
      { ruleId: 'c', shadowedBy: 'a' },
    ]);
  });

  it('compares the test as written, apart from the space around it', () => {
    expect(shadowedRules([rule('a', [condition('page_count', '> 5')]), rule('b', [condition('page_count', ' > 5 ')])])).toHaveLength(1);
    expect(shadowedRules([rule('a', [condition('page_count', '> 5')]), rule('b', [condition('page_count', '>5')])])).toEqual([]);
  });

  it('tells conditions apart by path and by how a list is read', () => {
    const total = condition('field_value', '> 1000', 'Invoice:Total');
    const tax = condition('field_value', '> 1000', 'Invoice:Tax');
    expect(shadowedRules([rule('a', [total]), rule('b', [tax])])).toEqual([]);
    const any = condition('section_classes', '"W2"', '', 'any');
    const all = condition('section_classes', '"W2"', '', 'all');
    expect(shadowedRules([rule('a', [any]), rule('b', [all])])).toEqual([]);
  });

  it('finds nothing in an empty table', () => {
    expect(shadowedRules([])).toEqual([]);
  });
});

describe('a rule that runs the document again', () => {
  // The server leaves run_from rules out on the run they ask for and on the run after a
  // review (without_run_from), so evaluation goes on to the rules after them there.
  const again = (id: string, conditions: RoutingCondition[]): RoutingRule => ({
    ...rule(id, conditions),
    actions: [{ type: 'run_from', start_at: 'extraction', overrides: { 'extraction.model': 'us.anthropic.claude-sonnet-4-6' } }],
  });
  const withActions = (id: string, conditions: RoutingCondition[], actions: RoutingRule['actions']): RoutingRule => ({
    ...rule(id, conditions),
    actions,
  });

  it('shadows no later rule, which still matches on the run again and after a review', () => {
    // escalate-demo: the escalation, then the built-in rule that holds the escalated run.
    expect(shadowedRules([again('escalate-to-sonnet', [ALERTS]), rule('builtin-confidence-alerts', [ALERTS])])).toEqual([]);
    expect(shadowedRules([again('escalate-everything', []), rule('b', [INVOICE])])).toEqual([]);
  });

  it('is shadowed by an earlier rule that covers it, as it is tried on a first run only', () => {
    expect(shadowedRules([rule('a', [ALERTS]), again('r', [ALERTS, INVOICE])])).toEqual([{ ruleId: 'r', shadowedBy: 'a' }]);
    expect(shadowedRules([again('r1', [ALERTS]), again('r2', [ALERTS])])).toEqual([{ ruleId: 'r2', shadowedBy: 'r1' }]);
  });

  it('leaves the next rule that wins every run to shadow what comes after it', () => {
    expect(shadowedRules([again('r', [ALERTS]), rule('a', [ALERTS]), rule('b', [ALERTS])])).toEqual([{ ruleId: 'b', shadowedBy: 'a' }]);
  });

  it('is unlike an override or no action, which win whenever they match', () => {
    const override = withActions('cheaper', [ALERTS], [{ type: 'override', overrides: { 'summarization.enabled': false } }]);
    const nothing = withActions('nothing', [ALERTS], []);

    expect(shadowedRules([override, rule('b', [ALERTS])])).toEqual([{ ruleId: 'b', shadowedBy: 'cheaper' }]);
    expect(shadowedRules([nothing, rule('b', [ALERTS])])).toEqual([{ ruleId: 'b', shadowedBy: 'nothing' }]);
  });
});
