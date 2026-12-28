// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The comparison shows a metric a run did not score as "Not scored", not as 0.
 *
 * A run with no ground truth stores its rates as nulls. The comparison printed them as
 * 0 and 0.000 beside the other run's measured values, which reads as a run that got
 * everything wrong (#3062). A run whose rates are all null does not make the accuracy
 * table appear on its own.
 */

import { render, screen, within } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));

import TestComparison from '../TestComparison';

const UNSCORED = {
  status: 'COMPLETE',
  testSetName: 'set',
  context: 'ctx',
  totalCost: 0.5,
  overallAccuracy: null,
  accuracyBreakdown: { precision: null, recall: null, f1_score: null },
  splitClassificationMetrics: { page_level_accuracy: null, split_accuracy_with_order: null, total_pages: 0 },
};
const SCORED = {
  ...UNSCORED,
  overallAccuracy: 0.9,
  accuracyBreakdown: { precision: 0.8, recall: 0.7, f1_score: 0.75 },
  splitClassificationMetrics: { page_level_accuracy: 1, split_accuracy_with_order: 0.5, total_pages: 4 },
};

const rowCells = (label: string): string[] => {
  const row = screen.getAllByText(label, { exact: false, selector: 'td, td *' })[0].closest('tr');
  if (!row) throw new Error(`no row for ${label}`);
  return within(row)
    .getAllByRole('cell')
    .map((cell) => cell.textContent ?? '');
};

const renderComparison = async (metrics: Record<string, unknown>) => {
  graphql.mockResolvedValue({ data: { compareTestRuns: { configs: [], metrics: JSON.stringify(metrics) } } });
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={Object.keys(metrics)} />
      </MemoryRouter>
    </IntlProvider>,
  );
  // The component pauses 500 ms after the response to show 100% progress.
  await screen.findAllByText('Files Completed', { selector: 'td, td *' }, { timeout: 3000 });
};

describe('TestComparison metrics a run did not score', () => {
  it('shows them as Not scored beside the scored run', async () => {
    await renderComparison({ 'run-a': SCORED, 'run-b': UNSCORED });

    expect(rowCells('Page Level Accuracy').slice(1)).toEqual(['1.000', 'Not scored']);
    expect(rowCells('Split Accuracy With Order').slice(1)).toEqual(['0.500', 'Not scored']);
    expect(rowCells('Precision').slice(1)).toEqual(['0.800', 'Not scored']);
  });

  it('does not build the accuracy table from runs that scored nothing', async () => {
    await renderComparison({ 'run-a': UNSCORED, 'run-b': UNSCORED });

    expect(screen.getByText('No accuracy or split metrics data available')).toBeInTheDocument();
    expect(screen.queryByText('Page Level Accuracy', { exact: false })).toBeNull();
  });
});
