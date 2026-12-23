// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Policy rules that may hold values from one document, as `getConfigVersion`
// reports them (`policyRuleFindings`). The check runs on the server only
// (`idp_common.config.rule_specificity`); this module reads its answer and decides,
// for the rule as it is now edited, whether to flag it.

import { defineMessages, type NoMessageValues } from 'react-intl';

export interface PolicyRuleTrigger {
  kind: string;
  text: string;
}

export interface PolicyRuleFinding {
  policyType: string;
  rule: string;
  description: string;
  triggers: PolicyRuleTrigger[];
  reviewed: boolean;
  message: string;
}

export interface PolicyRuleFindings {
  findings: PolicyRuleFinding[];
  /** `CHECK_FAILED` when the server could not run the check. */
  error: string | null;
}

/** The `x-aws-idp-specificity-reviewed` mark on a rule. */
export interface SpecificityMark {
  name: string;
  description: string;
}

export type SpecificityFlag = 'flagged' | 'reviewed' | 'none';

const asString = (value: unknown): string => (typeof value === 'string' ? value : '');

const readFinding = (raw: unknown): PolicyRuleFinding | null => {
  if (!raw || typeof raw !== 'object') return null;
  const entry = raw as Record<string, unknown>;
  if (typeof entry.rule !== 'string' || !entry.rule) return null;
  const triggers = Array.isArray(entry.triggers)
    ? entry.triggers
        .filter((t): t is Record<string, unknown> => !!t && typeof t === 'object')
        .map((t) => ({ kind: asString(t.kind), text: asString(t.text) }))
        .filter((t) => t.text)
    : [];
  return {
    policyType: asString(entry.policyType),
    rule: entry.rule,
    description: asString(entry.description),
    triggers,
    reviewed: entry.reviewed === true,
    message: asString(entry.message),
  };
};

/** The response field, from a JSON string or an object; null when absent or unreadable. */
export const parsePolicyRuleFindings = (raw: unknown): PolicyRuleFindings | null => {
  let value: unknown = raw;
  if (typeof raw === 'string') {
    if (!raw.trim()) return null;
    try {
      value = JSON.parse(raw);
    } catch {
      return null;
    }
  }
  if (!value || typeof value !== 'object') return null;
  const { findings, error } = value as Record<string, unknown>;
  return {
    findings: Array.isArray(findings) ? findings.map(readFinding).filter((f): f is PolicyRuleFinding => f !== null) : [],
    error: typeof error === 'string' && error ? error : null,
  };
};

/** The finding for one rule of one policy class, if the server flagged it. */
export const findingFor = (
  findings: PolicyRuleFindings | null | undefined,
  policyType: string | undefined,
  ruleName: string | null | undefined,
): PolicyRuleFinding | undefined =>
  ruleName ? findings?.findings.find((f) => f.rule === ruleName && f.policyType === (policyType ?? '')) : undefined;

const readMark = (mark: unknown): SpecificityMark | null => {
  if (!mark || typeof mark !== 'object') return null;
  const { name, description } = mark as Record<string, unknown>;
  return typeof name === 'string' && typeof description === 'string' ? { name, description } : null;
};

/**
 * How a rule shows: `flagged` while its description is still the one the server
 * checked and no mark matches its current name and description; `reviewed` when a
 * mark matches; otherwise `none` (not flagged, or edited since it was checked —
 * the server checks it again when the profile is saved and reloaded).
 */
export const specificityFlag = (
  finding: PolicyRuleFinding | null | undefined,
  currentName: string,
  currentDescription: string | undefined,
  mark: unknown,
): SpecificityFlag => {
  if (!finding || (currentDescription ?? '') !== finding.description) return 'none';
  const current = readMark(mark);
  if (current && current.name === currentName && current.description === (currentDescription ?? '')) return 'reviewed';
  return 'flagged';
};

/** The mark that silences a rule for its current name and description. */
export const reviewedMark = (name: string, description: string | undefined): SpecificityMark => ({
  name,
  description: description ?? '',
});

export const specificityMessages = defineMessages<{
  badge: NoMessageValues;
  alertHeader: NoMessageValues;
  alertBody: NoMessageValues;
  triggerLabel: NoMessageValues;
  markReviewed: NoMessageValues;
  reviewed: NoMessageValues;
  summary: { readonly count: number };
  summaryBody: NoMessageValues;
  checkFailed: NoMessageValues;
}>({
  badge: {
    id: 'policySchema.specificity.badge',
    defaultMessage: 'May hold document values',
    description:
      'Warning badge on a policy rule in the Policy Schema tab when the rule may contain amounts, dates or account numbers of one document.',
  },
  alertHeader: {
    id: 'policySchema.specificity.alertHeader',
    defaultMessage: 'This rule may hold values from one document',
    description: 'Header of the warning about a document-specific policy rule, in the rule inspector of the Policy Schema tab.',
  },
  alertBody: {
    id: 'policySchema.specificity.alertBody',
    defaultMessage:
      'A policy rule should state a general requirement that any document of this type can be checked against. Reword the rule, or mark it as reviewed if the values are limits the policy states.',
    description: 'Explanation in the warning about a document-specific policy rule, in the rule inspector of the Policy Schema tab.',
  },
  triggerLabel: {
    id: 'policySchema.specificity.triggerLabel',
    defaultMessage: 'Found in the rule',
    description: 'Label before the list of text (amounts, dates, numbers) that made a policy rule look document-specific.',
  },
  markReviewed: {
    id: 'policySchema.specificity.markReviewed',
    defaultMessage: 'Mark as reviewed',
    description:
      'Button that silences the document-specific warning on a policy rule until its name or description changes. The change is saved with the profile.',
  },
  reviewed: {
    id: 'policySchema.specificity.reviewed',
    defaultMessage: 'Marked as reviewed',
    description: 'Status shown on a policy rule whose document-specific warning an admin marked as reviewed.',
  },
  summary: {
    id: 'policySchema.specificity.summary',
    defaultMessage: '{count, plural, one {# rule may} other {# rules may}} hold values from one document',
    description: 'Header of the warning at the top of the Policy Schema tab, with the number of flagged policy rules.',
  },
  summaryBody: {
    id: 'policySchema.specificity.summaryBody',
    defaultMessage:
      'These rules are marked with a warning below. Open each one to reword it, or mark it as reviewed. Nothing is changed automatically.',
    description: 'Body of the warning at the top of the Policy Schema tab about policy rules that may hold values from one document.',
  },
  checkFailed: {
    id: 'policySchema.specificity.checkFailed',
    defaultMessage: 'The policy rules could not be checked for values from one document. Reload the profile to try again.',
    description: 'Error shown at the top of the Policy Schema tab when the server could not run the document-specific check.',
  },
});
