// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Test Studio run list across a language switch (review-pr2-r2.md R1). A resizable Cloudscape table reads its
 * columns' widths once, when it mounts, so the list is keyed by them. Loaded in English and then switched to French
 * (Canada), whose catalog arrives after the switch as it does in the browser, every column is as wide as its whole
 * header on one line (the list does not wrap headers), and the two date columns as wide as their dates too, in each
 * language. The widths are the ones the table holds (`style.width`), not only the ones the code asks for.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React, { useState } from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import en from '../../../i18n/en.json';
import { formatDateTime } from '../../../i18n/format';
import frCA from '../../../i18n/fr-CA.json';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  getTestRuns: 'getTestRuns',
  deleteTests: 'deleteTests',
  abortTestRuns: 'abortTestRuns',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../TestRunnerStatus', () => ({ default: () => null }));

import TestResultsList from '../TestResultsList';

const EN = en as Record<string, { defaultMessage: string }>;
const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const CREATED = 'testStudio.resultsList.column.createdAt';
const COMPLETED = 'testStudio.resultsList.column.completedAt';

/** Created and completed at a date and time at their longest: two-digit month, day, hour, minute and second. */
const AT = new Date(2026, 11, 28, 22, 58, 58);
const run = (testRunId: string) => ({
  testRunId,
  testSetName: 'invoices',
  status: 'COMPLETE',
  filesCount: 1,
  createdAt: AT.toISOString(),
  completedAt: AT.toISOString(),
  context: '',
});

const NO_ACTIVE_RUNS: never[] = [];

const List = (): React.JSX.Element => {
  const [selected, setSelected] = useState<unknown[]>([]);
  const [hours, setHours] = useState(336);
  return (
    <TestResultsList
      timePeriodHours={hours}
      setTimePeriodHours={setHours}
      selectedItems={selected as never}
      setSelectedItems={setSelected as never}
      activeTestRuns={NO_ACTIVE_RUNS}
      onTestComplete={() => undefined}
    />
  );
};

const table = () => createWrapper(document.body).findTable()!;

/** Each header cell with text: its text and the width the table holds for it. */
const headerCells = (): Array<[string, number]> =>
  [...table().getElement().querySelectorAll<HTMLElement>('thead th')]
    .filter((th) => (th.textContent ?? '').trim() !== '')
    .map((th) => [(th.textContent ?? '').trim(), parseFloat(th.style.width)]);

/** A one-line text's width as the list estimates it: 8 px a character, plus the header cell's 72 px. */
const oneLine = (text: string): number => text.length * 8 + 72;

/** Every header fits on one line, and the two date columns fit `date`, which the cells show. */
const expectColumnsToFit = (date: string, dateHeaders: readonly string[]): void => {
  expect(table().getElement().textContent).toContain(date);
  const cells = headerCells();
  expect(cells.length).toBeGreaterThanOrEqual(8);
  for (const [text, width] of cells) {
    expect(width, `« ${text} » (${width}px)`).toBeGreaterThanOrEqual(oneLine(text));
  }
  for (const header of dateHeaders) {
    const width = cells.find(([text]) => text === header)?.[1];
    expect(width, `« ${header} »'s dates « ${date} »`).toBeGreaterThanOrEqual(oneLine(date));
  }
};

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the run list across a language switch', () => {
  it('fits every header and both date columns in English, and in French after a switch', async () => {
    graphql.mockResolvedValue({ data: { getTestRuns: [run('run-a'), run('run-b')] } });
    const view = renderWithIntl(
      <MemoryRouter initialEntries={['/test-studio?tab=executions']}>
        <List />
      </MemoryRouter>,
      { locale: 'en', enabledLocales: ['en', 'fr-CA'] },
    );
    await waitFor(() => expect(table()?.findRows()).toHaveLength(2));
    expectColumnsToFit(formatDateTime(AT, 'en'), [EN[CREATED].defaultMessage, EN[COMPLETED].defaultMessage]);

    // The French catalog loads once the language changes, after the first render in French.
    setFixtureCatalog('fr-CA', FR);
    view.setLocale('fr-CA');
    await waitFor(() => expect(headerCells().map(([text]) => text)).toContain(FR[CREATED]));
    expectColumnsToFit(formatDateTime(AT, 'fr-CA'), [FR[CREATED], FR[COMPLETED]]);
  });
});
