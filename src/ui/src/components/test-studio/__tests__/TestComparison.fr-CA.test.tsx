// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Compare Test Runs page under French (Canada), with the real catalog: its title, its
 * section headings, its row and column labels, the values it writes itself (N/A, a
 * duration, a subtotal) and the text of a metric's information icon are French. They were
 * English in every language (#3061). The names the server sends (a cost context, a service)
 * are shown as they are, and the CSV export keeps its English headings
 * (TestComparison.exportLocale.test.tsx).
 */

import { render, screen, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { act } from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));

import TestComparison from '../TestComparison';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

/** A catalog text as getByText reads the page: its no-break spaces (before a colon) as spaces. */
const shown = (id: string): string => FR_CA[id].replace(/\s+/g, ' ');

const run = (overrides: Record<string, unknown>) => ({
  status: 'COMPLETE',
  testSetName: 'set',
  context: 'ctx',
  totalCost: 0.5,
  overallAccuracy: 0.9,
  createdAt: '2026-01-01T12:00:00Z',
  completedAt: '2026-01-01T12:02:05Z',
  costBreakdown: { OCR: { 'textract/detect_document_text_pages': { value: 3, estimated_cost: 0.25 } } },
  ...overrides,
});

const rowCells = (label: string): string[] => {
  const row = screen.getAllByText(label, { exact: false, selector: 'td, td *' })[0].closest('tr');
  if (!row) throw new Error(`no row for ${label}`);
  return within(row)
    .getAllByRole('cell')
    .map((cell) => cell.textContent ?? '');
};

const renderInFrench = async () => {
  graphql.mockResolvedValue({
    data: {
      compareTestRuns: {
        configs: [],
        metrics: JSON.stringify({ 'run-a': run({}), 'run-b': run({ context: null, completedAt: null }) }),
      },
    },
  });
  render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>
    </IntlProvider>,
  );
  // The component pauses 500 ms after the response to show 100% progress.
  await screen.findAllByText(FR_CA['testStudio.comparison.row.filesCompleted'], { selector: 'td, td *' }, { timeout: 3000 });
};

describe('Compare Test Runs in French (Canada)', () => {
  it('titles the page and its sections in French', async () => {
    await renderInFrench();
    expect(screen.getByText('Comparer les exécutions de test (2)')).toBeInTheDocument();
    expect(screen.getByText(FR_CA['testStudio.comparison.performance.header'])).toBeInTheDocument();
    expect(screen.getByText(FR_CA['testStudio.comparison.lowest.header'])).toBeInTheDocument();
    expect(screen.getByText(shown('testStudio.comparison.config.empty'))).toBeInTheDocument();
    expect(screen.getByText(FR_CA['testStudio.comparison.cost.header'])).toBeInTheDocument();
    expect(screen.getByText(FR_CA['testStudio.comparison.usage.header'])).toBeInTheDocument();
    for (const english of ['Compare Test Runs (2)', 'Performance Metrics', 'Cost Breakdown Comparison', 'Usage Breakdown Comparison']) {
      expect(screen.queryByText(english)).not.toBeInTheDocument();
    }
  });

  it('labels the rows and writes its own values in French', async () => {
    await renderInFrench();
    // « S. O. », with the no-break space the glossary asks for (ruling 38), read from the catalog.
    const notAvailable = FR_CA['testStudio.comparison.notAvailable'];
    expect(notAvailable).toBe('S.\u00a0O.');
    expect(rowCells(FR_CA['testStudio.comparison.row.context']).slice(1)).toEqual(['ctx', notAvailable]);
    expect(rowCells(FR_CA['testStudio.comparison.row.duration']).slice(1)).toEqual(['2 min 5 s', notAvailable]);
    expect(screen.getAllByText('Métrique').length).toBeGreaterThan(0);
    expect(screen.queryByText('Files Completed')).not.toBeInTheDocument();
    expect(screen.queryByText('N/A')).not.toBeInTheDocument();
  });

  it('names the cost subtotal in French around the context the server sent', async () => {
    await renderInFrench();
    expect(screen.getByText('Sous-total OCR')).toBeInTheDocument();
    expect(screen.queryByText('OCR Subtotal')).not.toBeInTheDocument();
    expect(screen.getAllByText('Service/API').length).toBeGreaterThan(0);
  });

  it('explains a metric in French when its information icon is opened', async () => {
    await renderInFrench();
    // The metric's name inside the button's label is French too.
    const name = FR_CA['testStudio.metricInfo.ariaLabel'].replace('{metric}', FR_CA['testStudio.metricInfo.name.avgAccuracy']);
    expect(name).toBe('Renseignements sur la métrique Exactitude moyenne');
    const icon = screen.getByRole('button', { name });
    const popover = createWrapper(icon).findPopover();
    if (!popover) throw new Error('no popover');
    act(() => popover.findTrigger().click());
    expect(await screen.findByText(shown('testStudio.metricInfo.avgAccuracy'))).toBeInTheDocument();
  });
});
