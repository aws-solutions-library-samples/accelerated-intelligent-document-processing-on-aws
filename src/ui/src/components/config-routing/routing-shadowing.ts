// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Rules that can never match. The table is first-hit: a document takes the outcome of the
// first enabled rule whose conditions all hold. So a rule is unreachable when an earlier
// enabled rule asks for a subset of what it asks for: whenever the later rule's conditions
// hold, the earlier one's do too, and it wins. Conditions are compared as written (input,
// path, aggregate and test text), which finds the plain cases and never a false one.
//
// A table is evaluated two ways. On a document's first run every enabled rule is tried.
// On the run a `run_from` outcome asked for, and on the run after a review, the server
// leaves out the rules whose outcome is `run_from` (`without_run_from` in
// routing_step.py), so evaluation goes on to the rules after them. A `run_from` rule
// therefore wins only on a first run, and a later rule it covers still matches on those
// other runs: it shadows nothing. Any other rule (a review queue, an override, no action)
// wins whenever it matches. A `run_from` rule is itself tried on first runs only, so any
// earlier enabled rule that covers it, `run_from` or not, leaves it unreachable.
import { ACTION_RUN_FROM, type RoutingCondition, type RoutingRule } from './routing-types';

export interface ShadowedRule {
  /** The rule that can never match. */
  ruleId: string;
  /** The earlier rule that always matches first. */
  shadowedBy: string;
}

const conditionKey = (condition: RoutingCondition): string =>
  JSON.stringify([condition.input, condition.path.trim(), condition.aggregate, condition.test.trim()]);

/** True for a rule whose outcome runs the document again, which the server skips on a run again and after a review. */
const runsAgain = (rule: Pick<RoutingRule, 'actions'>): boolean => rule.actions.some((action) => action.type === ACTION_RUN_FROM);

/**
 * Each rule that an earlier enabled rule shadows, with the first such rule. A disabled
 * rule shadows nothing and is not reported: it does not run. A rule with no conditions
 * matches every document, so it shadows every rule after it, unless its outcome runs the
 * document again (see above).
 */
export const shadowedRules = (rules: readonly RoutingRule[]): ShadowedRule[] => {
  const shadowed: ShadowedRule[] = [];
  const earlier: { id: string; keys: string[]; runsAgain: boolean }[] = [];
  rules.forEach((rule) => {
    if (!rule.enabled) return;
    const keys = new Set(rule.conditions.map(conditionKey));
    const again = runsAgain(rule);
    const winner = earlier.find((candidate) => (again || !candidate.runsAgain) && candidate.keys.every((key) => keys.has(key)));
    if (winner) shadowed.push({ ruleId: rule.id, shadowedBy: winner.id });
    earlier.push({ id: rule.id, keys: [...keys], runsAgain: again });
  });
  return shadowed;
};
