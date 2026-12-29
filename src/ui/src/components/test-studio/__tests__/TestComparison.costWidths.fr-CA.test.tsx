// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The cost and usage tables of the page comparing test runs, which do not wrap, across a language switch, in English
 * and then in French (Canada), whose phases are the longest (« Classification selon les règles de politique » in a
 * 180 px column): every cell shows its whole text, on one line or wrapping in its column (the phases, units and
 * subtotals), each run's column is as wide as its longest amount or count, and the columns fit together in the
 * 1,136 px the page gives the table at 1,600 px with the navigation open, as measured in the UX test browser. The French
 * catalog arrives after the switch, as it does in the browser, so the widths must follow the language shown. The
 * widths are the ones the tables hold (`style.width`), not only the ones the code asks for.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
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

/** The longest phases and units the tables name, with a cost and a count in the thousands. */
const COST_BREAKDOWN = {
  PolicyClassification: { 'bedrock/converse_cacheWriteInputTokens': { value: 1234567, estimated_cost: 1234.5678 } },
  ClassesDiscoveryWithGroundTruth: { 'bedrock/converse_cacheReadInputTokens': { value: 12, estimated_cost: 0.0012 } },
  OCR: { 'textract/detect_document_text_pages': { value: 3, estimated_cost: 0.25 } },
};

const run = () => ({
  status: 'COMPLETE',
  testSetName: 'invoices',
  totalCost: 1234.819,
  createdAt: '2026-01-01T12:00:00Z',
  completedAt: '2026-01-01T12:02:05Z',
  costBreakdown: COST_BREAKDOWN,
});

/** The tables whose first column is Context, as `context` names it: the cost table and the usage table. */
const contextTables = (context: string): HTMLElement[] =>
  createWrapper(document.body)
    .findAllTables()
    .map((table) => table.getElement())
    .filter((table) => table.querySelector('thead th')?.textContent?.trim() === context);

/** A one-line cell text's width as the tables estimate it: 8 px a character, plus the cell's 40 px of padding. */
const oneLine = (text: string): number => text.length * 8 + 40;

/** The width the page gives either table at 1,600 px with the navigation open, as measured in the UX test browser. */
const PAGE_BOX = 1136;

/** The cell's text wraps in its column: it sits in an element whose white-space is normal. */
const wraps = (cell: Element): boolean =>
  [...cell.querySelectorAll<HTMLElement>('span')].some((span) => span.style.whiteSpace === 'normal');

/**
 * Every cell of both tables shows its whole text, on one line or wrapping, the columns fit the page together, and
 * `longest`, which a Context cell shows, is there.
 */
const expectCellsToFit = (context: string, longest: string): void => {
  const tables = contextTables(context);
  expect(tables).toHaveLength(2);
  expect(tables[0].textContent).toContain(longest);
  for (const table of tables) {
    const widths = [...table.querySelectorAll<HTMLElement>('thead th')].map((th) => parseFloat(th.style.width));
    const total = widths.reduce((sum, width) => sum + width, 0);
    expect(total, `the columns of the table that starts « ${context} » (${widths.join(' + ')})`).toBeLessThanOrEqual(PAGE_BOX);
    for (const row of table.querySelectorAll('tbody tr')) {
      row.querySelectorAll('td').forEach((cell, column) => {
        const text = (cell.textContent ?? '').trim();
        if (wraps(cell)) return;
        expect(widths[column], `« ${text} » (${widths[column]}px)`).toBeGreaterThanOrEqual(oneLine(text));
      });
    }
  }
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the cost and usage tables across a language switch', () => {
  it('show every phase, unit, subtotal, amount and count and fit the page, in English and in French after a switch', async () => {
    graphql.mockResolvedValue({
      data: { compareTestRuns: { configs: [], metrics: JSON.stringify({ 'run-a': run(), 'run-b': run() }) } },
    });
    const view = renderWithIntl(
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>,
      { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
    );
    // The page pauses 500 ms after the response to show its progress at 100%.
    await waitFor(() => expect(contextTables('Context')).toHaveLength(2), { timeout: 3000 });
    expectCellsToFit('Context', 'ClassesDiscoveryWithGroundTruth');

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    const context = FR['testStudio.comparison.column.context'];
    await waitFor(() => expect(contextTables(context)).toHaveLength(2), { timeout: 3000 });
    expectCellsToFit(context, FR['documents.estimatedCost.phase.policyClassification']);
  });
});
