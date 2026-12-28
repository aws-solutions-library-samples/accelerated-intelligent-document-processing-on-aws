// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio results page of a scored run under `fr-CA`, rendered from the marked catalog:
 * every text it shows comes from the catalog, apart from the run's own data (ids, the set's name,
 * the services and units the run metered) and the numbers and amounts `Intl` formats. That covers
 * the rows the page names from a backend key (the accuracy breakdown, the split classification
 * and graded packet metrics), the information icons' accessible labels, and the cost breakdown's
 * Not priced, N/A and em-dash cells.
 */

import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [{ versionName: 'lending' }] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { getTestRun } from '../../../graphql/generated';
import TestResults from '../TestResults';

const RUN = {
  testRunId: 'invoices-20260101-120000',
  testSetName: 'invoices',
  testSetId: 'set-1',
  status: 'COMPLETE',
  completedFiles: 2,
  filesCount: 2,
  configVersion: 'lending',
  overallAccuracy: 0.9,
  averageConfidence: 0.8,
  weightedOverallScores: JSON.stringify({ 'a.pdf': 0.9, 'b.pdf': 0.5 }),
  totalCost: 0.0123,
  accuracyBreakdown: JSON.stringify({ precision: 0.9, recall: 0.8, f1_score: 0.85, false_alarm_rate: 0.1, false_discovery_rate: 0.05 }),
  splitClassificationMetrics: JSON.stringify({
    page_level_accuracy: 0.9,
    split_accuracy_with_order: 0.8,
    split_accuracy_without_order: 0.85,
    total_pages: 10,
    total_splits: 3,
    correctly_classified_pages: 9,
    correctly_split_with_order: 2,
    correctly_split_without_order: 3,
  }),
  gradedPacketMetrics: JSON.stringify({
    mean: { final_score: 0.9, clustering_score: 0.8, v_measure: 0.7, rand_index: 0.6, avg_ordering_score: 0.5 },
  }),
  confidenceMetrics: JSON.stringify({
    overall: {
      auroc: { value: 0.8 },
      ece: { value: 0.1 },
      brier: { value: 0.2 },
      error_capture_at_budget: { budgets: { '0.30': { pct_errors_caught: 0.6, gain: 2 } } },
    },
    coverage: { ratio: 0.9, fields_with_confidence: 9, fields_total: 10 },
  }),
  costBreakdown: JSON.stringify({
    Extraction: {
      'bedrock/claude_inputTokens': { estimated_cost: 0.0123, unit_cost: 0.000003, value: '4100', unit: 'inputTokens' },
      'bedrock/claude_totalTokens': { estimated_cost: 0, unit_cost: 0, value: '4600', unit: 'totalTokens' },
      'textract/analyze_pages': { estimated_cost: null, unit_cost: null, value: '2', unit: 'pages' },
      'textract/detect_pages': { estimated_cost: 0, unit_cost: 0.0015, unit: 'pages' },
    },
  }),
};

/** The run's own data, shown as it is, and the money symbol `formatUsDollars` writes in every locale. */
const ALLOWED = [
  RUN.testRunId,
  RUN.testSetName,
  'lending',
  'a.pdf',
  'b.pdf',
  'Extraction',
  'bedrock/claude',
  'textract/analyze',
  'textract/detect',
  'inputTokens',
  'totalTokens',
  'pages',
  'US$',
  // The file formats the configuration export offers, named as they are in every language.
  'JSON',
  'YAML',
  // Cloudscape's own French built-ins: the success alert's icon and the dialogs' close button.
  'Réussi',
  'Fermer le modal',
];

afterEach(() => {
  graphql.mockReset();
});

describe('the results page under fr-CA', () => {
  it('takes every text it shows from the catalog, the metric rows and their icons included', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === getTestRun ? { data: { getTestRun: RUN } } : { data: { getTestSets: [] } },
    );
    renderWithIntl(<TestResults testRunId={RUN.testRunId} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await screen.findByText(/⟦Additional Metrics⟧/);
    fireEvent.click(screen.getByText(/⟦Additional Metrics⟧/));

    const page = document.body;
    // Rows named from backend keys, each from the catalog.
    for (const name of [
      'Precision',
      'F1 Score',
      'False Alarm Rate',
      'Split Accuracy Without Order',
      'Total Pages',
      'Correctly Classified Pages',
      'Final Score',
      'V Measure',
      'Avg Ordering Score',
    ]) {
      expect(page.textContent).toContain(`⟦${name}⟧`);
    }
    // The cost breakdown's words.
    expect(page.textContent).toContain('⟦Not priced⟧');
    expect(page.textContent).toContain('⟦N/A⟧');
    // An information icon names its metric from the catalog.
    expect(page.querySelector('[aria-label="⟦Information about the ⟧⟦Precision⟧⟦ metric⟧"]')).not.toBeNull();

    expect(textOutsideCatalog(page, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});
