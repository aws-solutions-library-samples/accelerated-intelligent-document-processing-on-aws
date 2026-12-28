// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Metric column of the accuracy and split tables of the page comparing test runs (the table of the main
 * metrics and its Additional metrics), which do not wrap, across a language switch: it is as wide as every metric
 * name it shows on one line, in English and then in French (Canada), whose names are the longest (« Classification :
 * Exactitude du fractionnement avec ordre » in a 410 px column). The summary table above them, at 260 px, is not
 * this test's: its French names fit it. The French catalog arrives after the switch, as it does in the browser, so the widths must follow the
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

const run = (accuracy: number) => ({
  status: 'COMPLETE',
  testSetName: 'invoices',
  totalCost: 0.5,
  overallAccuracy: accuracy,
  createdAt: '2026-01-01T12:00:00Z',
  completedAt: '2026-01-01T12:02:05Z',
  weightedOverallScores: JSON.stringify({ 'a.pdf': accuracy }),
  splitClassificationMetrics: {
    page_level_accuracy: accuracy,
    split_accuracy_with_order: accuracy,
    split_accuracy_without_order: accuracy,
  },
});

/** The tables whose first column is Metric, as `metric` names it, and that name `group`'s metrics. */
const metricTables = (metric: string, group: string): HTMLElement[] =>
  createWrapper(document.body)
    .findAllTables()
    .map((table) => table.getElement())
    .filter((table) => table.querySelector('thead th')?.textContent?.trim() === metric && (table.textContent ?? '').includes(group));

/** A one-line cell text's width as the tables estimate it: 8 px a character, plus the cell's 40 px of padding. */
const oneLine = (text: string): number => text.length * 8 + 40;

/** Every Metric cell fits its column on one line, and `longest`, a metric name, is among them. */
const expectNamesToFit = (metric: string, group: string, longest: string): void => {
  const tables = metricTables(metric, group);
  expect(tables.length).toBeGreaterThanOrEqual(1);
  const names: string[] = [];
  for (const table of tables) {
    const width = parseFloat(table.querySelector<HTMLElement>('thead th')!.style.width);
    for (const row of table.querySelectorAll('tbody tr')) {
      const name = (row.querySelector('td')?.textContent ?? '').replace(/\s+/g, ' ').trim();
      names.push(name);
      expect(width, `« ${name} » (${width}px)`).toBeGreaterThanOrEqual(oneLine(name));
    }
  }
  expect(names).toContain(longest);
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Metric column across a language switch', () => {
  it('fits every metric name in English, and in French after a switch', async () => {
    graphql.mockResolvedValue({
      data: { compareTestRuns: { configs: [], metrics: JSON.stringify({ 'run-a': run(0.9), 'run-b': run(0.8) }) } },
    });
    const view = renderWithIntl(
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>,
      { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
    );
    // The page pauses 500 ms after the response to show its progress at 100%.
    await waitFor(() => expect(metricTables('Metric', 'Extraction:').length).toBeGreaterThanOrEqual(1), { timeout: 3000 });
    expectNamesToFit('Metric', 'Extraction:', 'Classification: Split Accuracy With Order');

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    const metric = FR['testStudio.comparison.column.metric'];
    // « Extraction : », with the no-break space the catalog puts before the colon.
    const group = 'Extraction\u00a0:';
    await waitFor(() => expect(metricTables(metric, group).length).toBeGreaterThanOrEqual(1), { timeout: 3000 });
    expectNamesToFit(metric, group, 'Classification : Exactitude du fractionnement avec ordre');
  });
});
