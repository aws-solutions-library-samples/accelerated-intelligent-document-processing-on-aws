// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page of a run that scored nothing does not show its metrics as zeros.
 *
 * A run whose test set has no published ground truth completes with its accuracy
 * metrics stored as nulls: the aggregation keeps "not measured" apart from a measured
 * 0. The page printed the nulls as 0, so "No Accuracy Data" sat above a table reading
 * "Classification: Page Level Accuracy 0", which reads as 0% (#3062). The run below is
 * the shape such a run has in the tracking table: every rate null, every count 0.
 */

import { screen } from '@testing-library/react';
import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { getTestRun } from '../../../graphql/generated';
import TestResults from '../TestResults';

const UNSCORED_SPLIT = {
  page_level_accuracy: null,
  split_accuracy_with_order: null,
  split_accuracy_without_order: null,
  total_pages: 0,
  total_splits: 0,
  correctly_classified_pages: 0,
  correctly_split_with_order: 0,
  correctly_split_without_order: 0,
};
const UNSCORED_BREAKDOWN = { precision: null, recall: null, f1_score: null, false_alarm_rate: null, false_discovery_rate: null };

const run = (overrides: Record<string, unknown>) => ({
  testRunId: 'run-1',
  testSetName: 'set',
  status: 'COMPLETE',
  completedFiles: 1,
  filesCount: 1,
  overallAccuracy: null,
  totalCost: 0.25,
  costBreakdown: JSON.stringify({}),
  ...overrides,
});

const renderRun = async (overrides: Record<string, unknown>) => {
  graphql.mockImplementation(async ({ query }: { query: string }) =>
    query === getTestRun ? { data: { getTestRun: run(overrides) } } : { data: {} },
  );
  renderWithIntl(<TestResults testRunId="run-1" />);
  await screen.findByText('No Accuracy Data');
};

afterEach(() => {
  graphql.mockReset();
});

describe('TestResults for a run with nothing scored', () => {
  it('shows no accuracy table of zeros under the No Accuracy Data alert', async () => {
    await renderRun({
      accuracyBreakdown: JSON.stringify(UNSCORED_BREAKDOWN),
      splitClassificationMetrics: JSON.stringify(UNSCORED_SPLIT),
    });

    expect(screen.queryByText('Average Accuracy and Split Metrics')).toBeNull();
    expect(screen.queryByText('Page Level Accuracy', { exact: false })).toBeNull();
  });

  it('shows a metric it did not score as Not scored beside one it did', async () => {
    await renderRun({
      accuracyBreakdown: JSON.stringify(UNSCORED_BREAKDOWN),
      splitClassificationMetrics: JSON.stringify({ ...UNSCORED_SPLIT, page_level_accuracy: 0.5, total_pages: 2 }),
    });

    const pageLevel = screen.getByText('Page Level Accuracy', { exact: false }).closest('tr');
    expect(pageLevel).toHaveTextContent('0.500');
    const withOrder = screen.getByText('Split Accuracy With Order', { exact: false }).closest('tr');
    expect(withOrder).toHaveTextContent('Not scored');
    expect(withOrder).not.toHaveTextContent(/\b0(\.000)?\b/);
  });
});
