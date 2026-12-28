// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Compare Test Runs page under `fr-CA`, rendered from the marked catalog: every text it shows
 * comes from the catalog, apart from what the runs hold (ids, set names, profiles, the services
 * they metered, comparator names and their configured / auto-inferred source, which the panel's
 * description quotes as written) and what `Intl` formats. That covers the rows named from a
 * backend key, the information icons' accessible labels and the comparator panel's stand-in for a
 * run that recorded no comparator. The CSV keeps its English (TestComparison.exportLocale.test.tsx).
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [{ versionName: 'lending' }] }) }));

import TestComparison from '../TestComparison';

const run = (overrides: Record<string, unknown>) => ({
  status: 'COMPLETE',
  testSetName: 'invoices',
  context: 'baseline',
  configVersion: 'lending',
  totalCost: 0.5,
  overallAccuracy: 0.9,
  averageConfidence: 0.8,
  createdAt: '2026-01-01T12:00:00Z',
  completedAt: '2026-01-01T12:02:05Z',
  weightedOverallScores: JSON.stringify({ 'a.pdf': 0.9, 'b.pdf': 0.4 }),
  accuracyBreakdown: { precision: 0.9, recall: 0.8, f1_score: 0.85, false_alarm_rate: 0.1, false_discovery_rate: 0.05 },
  splitClassificationMetrics: {
    page_level_accuracy: 0.9,
    split_accuracy_with_order: 0.8,
    split_accuracy_without_order: 0.85,
    total_pages: 10,
    total_splits: 3,
    correctly_classified_pages: 9,
    correctly_split_with_order: 2,
    correctly_split_without_order: 3,
  },
  confidenceMetrics: JSON.stringify({
    overall: {
      auroc: { value: 0.8 },
      ece: { value: 0.1 },
      brier: { value: 0.2 },
      error_capture_at_budget: { budgets: { '0.30': { pct_errors_caught: 0.6, gain: 2 } } },
    },
    coverage: { ratio: 0.9, fields_with_confidence: 9, fields_total: 10 },
  }),
  fieldMetrics: { invoice_number: { tp: 8, fp: 1, tn: 0, fn: 1 } },
  costBreakdown: { OCR: { 'textract/detect_document_text_pages': { value: 3, estimated_cost: 0.25 } } },
  ...overrides,
});

const METRICS = {
  'run-a': run({}),
  'run-b': run({ context: 'tuned', overallAccuracy: 0.8 }),
  _comparator_diff: [
    {
      attribute: 'invoice_number',
      entries: {
        'run-a': { comparator: 'ExactComparator', source: 'configured' },
        'run-b': { threshold: 0.8, source: 'auto-inferred' },
      },
    },
  ],
};

/** What the runs hold, shown as it is. */
const ALLOWED = [
  'run-a',
  'run-b',
  'invoices',
  'baseline',
  'tuned',
  'lending',
  'a.pdf',
  'b.pdf',
  'invoice_number',
  'OCR',
  'textract/detect_document_text',
  'pages',
  'ExactComparator',
  '(configured)',
  '(auto-inferred)',
  'extraction.model',
  'claude-a',
  'claude-b',
  'US$',
  // Cloudscape's own French built-ins: the dialogs' close button.
  'Fermer le modal',
];

describe('Compare Test Runs under fr-CA', () => {
  it('takes every text it shows from the catalog', async () => {
    graphql.mockResolvedValue({
      data: {
        compareTestRuns: {
          configs: [{ setting: 'extraction.model', values: JSON.stringify({ 'run-a': 'claude-a', 'run-b': 'claude-b' }) }],
          metrics: JSON.stringify(METRICS),
        },
      },
    });
    renderWithIntl(
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    // The component pauses 500 ms after the response to show 100% progress.
    const additional = await screen.findAllByText(/⟦Additional Metrics⟧/, undefined, { timeout: 3000 });
    additional.forEach((section) => fireEvent.click(section));

    const page = document.body;
    for (const name of ['F1 Score', 'False Discovery Rate', 'Total Splits', 'Correctly Split With Order']) {
      expect(page.textContent).toContain(`⟦${name}⟧`);
    }
    // A run that recorded no comparator.
    expect(page.textContent).toContain('⟦unknown⟧');
    expect(page.querySelector('[aria-label="⟦Information about the ⟧⟦Avg Accuracy⟧⟦ metric⟧"]')).not.toBeNull();

    expect(textOutsideCatalog(page, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('the comparator panel in English', () => {
  it('names a run with no comparator unknown, as before', async () => {
    graphql.mockResolvedValue({ data: { compareTestRuns: { configs: [], metrics: JSON.stringify(METRICS) } } });
    const { IntlProvider } = await import('react-intl');
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
        </MemoryRouter>
      </IntlProvider>,
    );
    const cell = await screen.findByText('unknown', { exact: false }, { timeout: 3000 });
    expect(cell.textContent).toBe('unknown @ 0.80 (auto-inferred)');
  });
});
