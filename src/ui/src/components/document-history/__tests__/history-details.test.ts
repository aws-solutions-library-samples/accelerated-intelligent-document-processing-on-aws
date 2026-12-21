// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import type { DocumentHistoryEntry } from '../history-api';

import { historyDetailLines, historyRunOrCycle } from '../history-details';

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

describe('historyDetailLines for a routing rule that runs the document again', () => {
  // The entry as the workflow tracker stores it (idp_common.run_plan.routing_rerun).
  const stored = {
    start_at: 'classification',
    from_profile: 'routing-demo',
    to_profile: 'plain-text',
    routed_by: {
      table_id: 'review-routing',
      rule_id: 'poor-scan',
      rule_label: 'Poor scan',
      inputs: { 'ocr_confidence()': '46.1', 'field_value("Applicant:Name","any")': '["ZETA-PII-4417"]' },
    },
  };

  it('shows the start step, both profiles and the routing rule', () => {
    const lines = historyDetailLines(intl, entry('rerun_by_routing', stored));

    expect(lines).toEqual(['Routing rule: Poor scan', 'Start step: Classification', 'Profile: routing-demo → plain-text']);
  });

  it('names the settings the routing rule changed, never their values', () => {
    const overrides = { 'extraction.model': 'us.anthropic.claude-sonnet-4-6', 'extraction.temperature': 0.2 };
    const lines = historyDetailLines(intl, entry('rerun_by_routing', { ...stored, to_profile: undefined, overrides }));

    expect(lines).toContain('Settings changed: extraction.model and extraction.temperature');
    expect(lines.join('\n')).not.toContain('claude-sonnet');
    expect(lines.join('\n')).not.toContain('0.2');
  });

  it('never shows a value the routing rule read', () => {
    const lines = historyDetailLines(intl, entry('rerun_by_routing', stored)).join('\n');

    expect(lines).not.toContain('ZETA-PII-4417');
    expect(lines).not.toContain('46.1');
  });

  it('names the default outcome when no routing rule matched', () => {
    const lines = historyDetailLines(intl, entry('rerun_by_routing', { ...stored, routed_by: { rule_id: '' } }));

    expect(lines[0]).toBe('Default outcome');
  });

  it.each([
    ['aborted', 'Not started: the document was aborted.'],
    ['unreadable', 'Not started: the request the run left could not be read.'],
    ['failed', 'Not started: the run ended as FAILED.'],
  ])('says why a run was not started (%s)', (reason, line) => {
    const lines = historyDetailLines(intl, entry('rerun_by_routing_not_run', { ...stored, reason, message: 'ignored' }));

    expect(lines).toContain(line);
    expect(lines).not.toContain(reason);
  });

  it('gives a refusal with its explanation', () => {
    const lines = historyDetailLines(
      intl,
      entry('rerun_by_routing_not_run', {
        ...stored,
        reason: 'REVISION_HAS_PREPROCESSING_HOOK',
        message: "Revision r2 of 'plain-text' has a preprocessing hook.",
      }),
    );

    expect(lines).toContain("Not started: Revision r2 of 'plain-text' has a preprocessing hook.");
    expect(lines).not.toContain('REVISION_HAS_PREPROCESSING_HOOK');
  });
});

describe('the two routing rule entries that change settings', () => {
  // A run_from with overrides ends the run; an override changes the rest of it. Both
  // name the settings the same way, and only the run-again entry has its run lines.
  const rerun = entry('rerun_by_routing', {
    start_at: 'extraction',
    overrides: { 'extraction.model': 'us.anthropic.claude-sonnet-4-6' },
    routed_by: { rule_id: 'alerts', rule_label: 'Confidence alerts' },
  });
  const overridden = entry('overridden_by_routing', {
    stage: 'post_classification',
    table_id: 'escalate',
    rule_id: 'long',
    rule_label: 'Long documents',
    override_keys: ['extraction.model'],
    routed_by: { overrides: { 'extraction.model': 'us.anthropic.claude-sonnet-4-6' } },
  });

  it('give the same settings line', () => {
    expect(historyDetailLines(intl, rerun)).toContain('Settings changed: extraction.model');
    expect(historyDetailLines(intl, overridden)).toContain('Settings changed: extraction.model');
  });

  it('keep the run-again lines on the run-again entry only', () => {
    expect(historyDetailLines(intl, rerun)).toContain('Start step: Extraction');
    expect(historyDetailLines(intl, overridden).join('\n')).not.toMatch(/Start step|Profile:|Not started/);
  });

  it('list each setting once', () => {
    const lines = historyDetailLines(intl, overridden).filter((line) => line.startsWith('Settings changed'));

    expect(lines).toEqual(['Settings changed: extraction.model']);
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
    expect(lines).toContain('Settings changed: extraction.model and summarization.enabled');
  });

  it('shows no value it set', () => {
    expect(historyDetailLines(intl, overridden).join('\n')).not.toContain('claude-sonnet');
  });
});

describe('the run an entry belongs to', () => {
  const withRun = (event: string, runId: string | null): DocumentHistoryEntry =>
    ({ ...entry(event, {}), source: 'run', runId, cycleId: null }) as DocumentHistoryEntry;

  it('is none for a Settings changed by a routing rule entry, whose run has no id yet', () => {
    expect(historyRunOrCycle(withRun('overridden_by_routing', null))).toBeUndefined();
  });

  it('is none for a run that ended without an id, as the same column reads it', () => {
    expect(historyRunOrCycle(withRun('run_finished', null))).toBeUndefined();
  });

  it('is the run id when the entry has one', () => {
    expect(historyRunOrCycle(withRun('run_finished', '20261221T194037Z-doc.pdf-1d4053bc'))).toBe('20261221T194037Z-doc.pdf-1d4053bc');
  });
});
