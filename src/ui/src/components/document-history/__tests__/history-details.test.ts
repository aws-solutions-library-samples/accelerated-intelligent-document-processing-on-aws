// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import type { DocumentHistoryEntry } from '../history-api';

import { historyDetailLines } from '../history-details';

const intl = createIntl({ locale: 'en', messages: {} });

const entry = (event: string, details: unknown): DocumentHistoryEntry =>
  ({
    id: 'hist#1',
    at: '2026-12-02T10:00:00.000Z',
    event,
    actor: 'alice@example.com',
    source: 'doc',
    legacy: false,
    details: JSON.stringify(details),
  }) as DocumentHistoryEntry;

describe('historyDetailLines', () => {
  it('lists the sections and pages the server records, keyed section_id and page_id', () => {
    const lines = historyDetailLines(
      intl,
      entry('changes_processed', {
        sections: [{ section_id: '2', is_new: true }],
        pages: [{ page_id: 3, text_modified: true }],
      }),
    );
    expect(lines).toContain('Sections: 2');
    expect(lines).toContain('Pages: 3');
  });
});

describe('a Settings changed by a routing rule entry', () => {
  const overridden = entry('overridden_by_routing', {
    stage: 'post_classification',
    table_id: 'escalate',
    rule_id: 'long',
    rule_label: 'Long documents',
    override_keys: ['extraction.model', 'summarization.enabled'],
    routed_by: { overrides: { 'extraction.model': 'us.anthropic.claude-sonnet-4-6', 'summarization.enabled': false } },
  });

  it('names the routing rule and the settings it changed', () => {
    const lines = historyDetailLines(intl, overridden);

    expect(lines).toContain('Routing rule: Long documents');
    expect(lines).toContain('Settings changed: extraction.model, summarization.enabled');
  });

  it('shows no value it set', () => {
    expect(historyDetailLines(intl, overridden).join('\n')).not.toContain('claude-sonnet');
  });
});
