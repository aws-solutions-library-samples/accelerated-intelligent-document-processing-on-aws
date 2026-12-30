// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Policy Discovery's structured warnings (the job's `warnings` attribute): the
// upload looks like a sample rather than a policy (SAMPLE_INPUT), or a saved rule
// may hold values from one document (DOCUMENT_SPECIFIC_RULE). The rules are saved
// either way; the warnings say what to review in the Policy Schema tab.

import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

import { describeServerText } from '../../hooks/utils/graphql-error';

export type DiscoveryWarningCode = 'SAMPLE_INPUT' | 'DOCUMENT_SPECIFIC_RULE';

export interface DiscoveryWarning {
  code: DiscoveryWarningCode;
  rule?: string;
  text?: string;
  message: string;
}

const CODES: ReadonlySet<string> = new Set<DiscoveryWarningCode>(['SAMPLE_INPUT', 'DOCUMENT_SPECIFIC_RULE']);

const optionalString = (value: unknown): string | undefined => (typeof value === 'string' && value ? value : undefined);

/** The job's warnings from a JSON string or an array; malformed entries are dropped. */
export const parseDiscoveryWarnings = (raw: unknown): DiscoveryWarning[] => {
  let value: unknown = raw;
  if (typeof raw === 'string') {
    if (!raw.trim()) return [];
    try {
      value = JSON.parse(raw);
    } catch {
      return [];
    }
  }
  if (!Array.isArray(value)) return [];
  const warnings: DiscoveryWarning[] = [];
  for (const entry of value) {
    if (!entry || typeof entry !== 'object') continue;
    const { code, rule, text, message } = entry as Record<string, unknown>;
    if (typeof code !== 'string' || !CODES.has(code) || typeof message !== 'string' || !message) continue;
    warnings.push({
      code: code as DiscoveryWarningCode,
      rule: optionalString(rule),
      text: optionalString(text),
      message,
    });
  }
  return warnings;
};

export const hasSampleInput = (warnings: readonly DiscoveryWarning[]): boolean => warnings.some((w) => w.code === 'SAMPLE_INPUT');

export const discoveryWarningMessages = defineMessages<{
  sampleHeader: NoMessageValues;
  rulesHeader: NoMessageValues;
  count: { readonly count: number };
  sampleInput: NoMessageValues;
  documentSpecificRule: { readonly rule: string; readonly text: string };
}>({
  sampleHeader: {
    id: 'discovery.warnings.sampleHeader',
    defaultMessage: 'This document looks like a sample',
    description:
      'Header of the warning on a Policy Discovery job when the uploaded document looks like a sample document (for example one bank statement) rather than a policy that states rules.',
  },
  rulesHeader: {
    id: 'discovery.warnings.rulesHeader',
    defaultMessage: 'Some rules may hold values from one document',
    description:
      'Header of the warning on a Policy Discovery job when some saved policy rules contain amounts, dates or account numbers that look like the values of one document.',
  },
  count: {
    id: 'discovery.warnings.count',
    defaultMessage: '{count, plural, one {# warning} other {# warnings}}',
    description: 'Status shown in the Policy Discovery jobs table for a completed job that has warnings.',
  },
  sampleInput: {
    id: 'discovery.warnings.sampleInput',
    defaultMessage:
      'The uploaded document looks like a sample, not a policy. The rules were inferred for its document type; review them in the Policy Schema tab.',
    description:
      'One bullet of the warning on a Policy Discovery job page: the uploaded document looks like a sample document rather than a policy, so the saved rules were inferred from its document type. The Policy Schema tab is the Policy Schema tab of the Configuration page; use its translated name.',
  },
  documentSpecificRule: {
    id: 'discovery.warnings.documentSpecificRule',
    defaultMessage: "Rule ''{rule}'' may hold values from one document: {text}",
    description:
      'One bullet of the warning on a Policy Discovery job page about a saved policy rule that may hold values from one document. {rule} is the name of the policy rule, kept as written. {text} is the list of amounts, dates or numbers found in the rule, separated by commas, kept as written. Reuse the French of policySchema.specificity.* where the meaning is the same ("may hold values from one document").',
  },
});

/**
 * One warning as the page words it. The two coded warnings are worded here, with the English the
 * backend sends byte for byte; an entry with no `rule` or no `text` (such as the backend's
 * "...and N more rules" entry) stays as the backend sent it.
 */
export const describeDiscoveryWarning = (warning: DiscoveryWarning, intl: Pick<IntlShape, 'formatMessage'>): string => {
  if (warning.code === 'SAMPLE_INPUT') return intl.formatMessage(discoveryWarningMessages.sampleInput);
  if (warning.rule && warning.text) {
    return intl.formatMessage(discoveryWarningMessages.documentSpecificRule, { rule: warning.rule, text: warning.text });
  }
  return describeServerText(warning.message, intl);
};
