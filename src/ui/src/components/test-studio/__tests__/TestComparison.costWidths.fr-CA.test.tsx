// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The cost and usage tables of the page comparing test runs, which do not wrap, across a language switch: each
 * column is as wide as every phase, unit, subtotal, amount and count it shows on one line, in English and then in
 * French (Canada), whose phases are the longest (« Classification selon les règles de politique » in a 180 px
 * column). The French catalog arrives after the switch, as it does in the browser, so the widths must follow the
 * language shown. The widths are the ones the tables hold (`style.width`), not only the ones the code asks for.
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

/** Every cell of both tables fits its column on one line, and `longest`, which a Context cell shows, is there. */
const expectCellsToFit = (context: string, longest: string): void => {
  const tables = contextTables(context);
  expect(tables).toHaveLength(2);
  expect(tables[0].textContent).toContain(longest);
  for (const table of tables) {
    const widths = [...table.querySelectorAll<HTMLElement>('thead th')].map((th) => parseFloat(th.style.width));
    for (const row of table.querySelectorAll('tbody tr')) {
      row.querySelectorAll('td').forEach((cell, column) => {
        const text = (cell.textContent ?? '').trim();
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
  it('fit every phase, unit, subtotal, amount and count in English, and in French after a switch', async () => {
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
