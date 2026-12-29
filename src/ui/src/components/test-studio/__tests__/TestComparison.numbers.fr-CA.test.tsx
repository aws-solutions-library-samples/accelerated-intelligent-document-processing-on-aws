// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The numbers the page comparing test runs writes itself, in French (Canada) and in English: the summary's average
 * weighted overall score and the field metrics table's accuracy, precision, recall, AUROC, ECE, Brier and ECARB@30
 * take the UI's decimals and percent sign, as the rows beside them do (« 0,650 », « 60 % », « 2,0 »), where they
 * read « 0.650 », « 60% » and « 2.0 » on French screens (review round 3, S6). English reads as before.
 */
import { fireEvent, screen, within } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));

import TestComparison from '../TestComparison';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const run = () => ({
  status: 'COMPLETE',
  testSetName: 'invoices',
  totalCost: 0.5,
  overallAccuracy: 0.9,
  createdAt: '2026-01-01T12:00:00Z',
  completedAt: '2026-01-01T12:02:05Z',
  weightedOverallScores: JSON.stringify({ 'a.pdf': 0.9, 'b.pdf': 0.4 }),
  fieldMetrics: { invoice_number: { tp: 8, fp: 1, tn: 0, fn: 1 } },
  confidenceMetrics: JSON.stringify({
    fields: {
      invoice_number: {
        auroc: { value: 0.8 },
        ece: { value: 0.1 },
        brier: { value: 0.2 },
        error_capture_at_budget: { budgets: { '0.30': { pct_errors_caught: 0.6, gain: 2 } } },
      },
    },
  }),
});

const renderIn = async (locale: 'en' | 'fr-CA', details: string) => {
  graphql.mockResolvedValue({
    data: { compareTestRuns: { configs: [], metrics: JSON.stringify({ 'run-a': run(), 'run-b': run() }) } },
  });
  const view = renderWithIntl(
    <MemoryRouter>
      <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
    </MemoryRouter>,
    { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
  );
  if (locale === 'fr-CA') {
    // The French catalog loads once the language changes, as in the browser.
    await screen.findByText(/View Details/, {}, { timeout: 3000 });
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
  }
  fireEvent.click(await screen.findByText(new RegExp(details), {}, { timeout: 3000 }));
};

/** The cells of the row whose first cell is `name`, their spaces (no-break ones included) as plain spaces. */
const rowCells = (name: string): string[] => {
  const row = screen.getAllByText(name, { selector: 'td, td *' })[0].closest('tr');
  if (!row) throw new Error(`no row for ${name}`);
  return within(row)
    .getAllByRole('cell')
    .map((cell) => (cell.textContent ?? '').replace(/\s/g, ' '));
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
});

describe('the numbers the comparison page writes', () => {
  it('take French decimals and percent signs in French (Canada)', async () => {
    await renderIn('fr-CA', 'Afficher les détails');
    expect(rowCells(FR['testStudio.comparison.row.averageWeightedScore']).slice(1)).toEqual(['0,650', '0,650']);
    expect(rowCells('invoice_number').slice(1)).toEqual(Array(2).fill('0,800 / 0,889 / 0,889 / 0,800 / 0,100 / 0,200 / 60 % (2,0x)'));
  });

  it('read as before in English', async () => {
    await renderIn('en', 'View Details');
    expect(rowCells('Average Weighted Overall Score').slice(1)).toEqual(['0.650', '0.650']);
    expect(rowCells('invoice_number').slice(1)).toEqual(Array(2).fill('0.800 / 0.889 / 0.889 / 0.800 / 0.100 / 0.200 / 60% (2.0x)'));
  });
});
