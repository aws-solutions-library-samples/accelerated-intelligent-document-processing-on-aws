// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Policy Discovery's structured warnings (the job's `warnings` attribute): the
// upload looks like a sample rather than a policy (SAMPLE_INPUT), or a saved rule
// may hold values from one document (DOCUMENT_SPECIFIC_RULE). The rules are saved
// either way; the warnings say what to review in the Policy Schema tab.

import { defineMessages, type NoMessageValues } from 'react-intl';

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
});
