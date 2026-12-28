// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The notice on the comparison page that names, run by run, the detailed metrics
 * the comparison left out to fit its one response, and the ones the run never
 * stored (#2713). Without it a run's field column reads as N/A there with nothing
 * saying why, the same as a run that produced no field metrics.
 */
import { screen } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));

import { ComparisonOmittedDetailNotice } from '../OmittedDetailNotice';
import TestComparison from '../TestComparison';

const HEADER = 'Some detailed metrics are not in this comparison';

describe('ComparisonOmittedDetailNotice', () => {
  it('renders nothing when no compared run is missing a part', () => {
    const { container } = renderWithIntl(
      <ComparisonOmittedDetailNotice
        runs={[
          { testRunId: 'r1' },
          { testRunId: 'r2', omittedDetail: [], comparisonOmittedDetail: [] },
          { testRunId: 'r3', omittedDetail: ['notADetailKey'], comparisonOmittedDetail: 'fieldMetrics' },
        ]}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('says a part the comparison left out is on the run’s results page, and links to it', () => {
    renderWithIntl(
      <ComparisonOmittedDetailNotice
        runs={[{ testRunId: 'run-a', omittedDetail: ['fieldMetrics'], comparisonOmittedDetail: ['fieldMetrics'] }, { testRunId: 'run-b' }]}
      />,
    );
    expect(screen.getByText(HEADER)).toBeInTheDocument();
    const line = screen.getByText(/Field Level Metrics is left out of this comparison because of its size/);
    expect(line).toHaveTextContent(
      'run-a: Field Level Metrics is left out of this comparison because of its size. The run’s results page shows it.',
    );
    expect(screen.getByRole('link', { name: 'run-a' })).toHaveAttribute('href', '#/test-studio?tab=results&testRunId=run-a');
    expect(screen.queryByText(/run-b/)).not.toBeInTheDocument();
    expect(screen.queryByText(/too large to store with the run/)).not.toBeInTheDocument();
  });

  it('tells a part its results page also lacks apart from one the comparison left out', () => {
    renderWithIntl(
      <ComparisonOmittedDetailNotice
        runs={[
          {
            testRunId: 'run-a',
            omittedDetail: ['confidenceMetrics', 'fieldMetrics', 'costBreakdown'],
            comparisonOmittedDetail: ['confidenceMetrics', 'fieldMetrics'],
          },
        ]}
      />,
    );
    expect(
      screen.getByText(/confidence calibration metrics and Field Level Metrics are left out of this comparison because of their size/),
    ).toHaveTextContent('The run’s results page shows them.');
    expect(screen.getByText(/Estimated Cost is too large to store with the run or to return with its results/)).toHaveTextContent(
      'so its results page does not show it either.',
    );
  });
});

describe('TestComparison', () => {
  it('shows the notice for a run whose field metrics the comparison left out', async () => {
    const run = { status: 'COMPLETE', testSetName: 'set', totalCost: 0.5 };
    graphql.mockResolvedValue({
      data: {
        compareTestRuns: {
          configs: [],
          metrics: JSON.stringify({
            'run-a': { ...run, fieldMetrics: {}, omittedDetail: ['fieldMetrics'], comparisonOmittedDetail: ['fieldMetrics'] },
            'run-b': { ...run, fieldMetrics: { 'Doc.total': { accuracy: 1 } } },
          }),
        },
      },
    });

    renderWithIntl(
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>,
    );

    // The component pauses 500 ms after the response to show 100% progress.
    expect(await screen.findByText(HEADER, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.getByText(/Field Level Metrics is left out of this comparison/)).toHaveTextContent(/^run-a:/);
  });
});
