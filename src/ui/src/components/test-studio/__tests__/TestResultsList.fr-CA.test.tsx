// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio run list's filter under French (Canada), with the real catalog: the
 * statuses it suggests read as the Status column shows them (TERMINÉE, ÉCHEC), where they
 * were the backend values in every language (#3061), and choosing one still filters on the
 * value itself. The Status column sorts by that text too.
 */

import { act, render, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React, { useState } from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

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

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const run = (testRunId: string, status: string) => ({
  testRunId,
  testSetName: 'invoices',
  status,
  filesCount: 1,
  createdAt: new Date(2026, 0, 1, 12, 0).toISOString(),
  completedAt: null,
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

const table = () => {
  const t = createWrapper(document.body).findTable();
  if (!t) throw new Error('run table not rendered');
  return t;
};

describe('the run filter in French (Canada)', () => {
  it('suggests statuses as the Status column shows them, and filters on the value', async () => {
    graphql.mockResolvedValue({ data: { getTestRuns: [run('run-ok', 'COMPLETE'), run('run-bad', 'FAILED')] } });
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        <MemoryRouter initialEntries={['/test-studio?tab=executions']}>
          <List />
        </MemoryRouter>
      </IntlProvider>,
    );
    await waitFor(() => expect(createWrapper(document.body).findTable()).not.toBeNull());

    const filter = table().findPropertyFilter()!;
    // The filter renders its dropdown with expandToViewport, outside the table.
    act(() => filter.focus());
    act(() => filter.setInputValue(`${FR_CA['testStudio.resultsList.column.status']} = `));
    const suggestions = filter
      .findDropdown({ expandToViewport: true })
      .findOptions()
      .map((option) => option.getElement().textContent ?? '');
    expect(suggestions).toEqual(expect.arrayContaining([expect.stringContaining('TERMINÉE'), expect.stringContaining('ÉCHEC')]));
    expect(suggestions.join(' ')).not.toMatch(/COMPLETE|FAILED/);
    // In the order the French reads (ÉCHEC before TERMINÉE), not the English codes' order.
    const statusSuggestions = suggestions.filter((text) => /TERMINÉE|ÉCHEC/.test(text));
    expect(statusSuggestions.map((text) => (text.includes('ÉCHEC') ? 'ÉCHEC' : 'TERMINÉE'))).toEqual(['ÉCHEC', 'TERMINÉE']);

    const failed = suggestions.findIndex((text) => text.includes('ÉCHEC'));
    act(() => filter.selectSuggestion(failed + 1, { expandToViewport: true }));
    const shown = table()
      .findRows()
      .map((row) => row.find('button')?.getElement().textContent ?? '');
    expect(shown).toEqual(['run-bad']);
  });

  it('sorts the Status column by the status shown', async () => {
    graphql.mockResolvedValue({ data: { getTestRuns: [run('run-1-ok', 'COMPLETE'), run('run-2-bad', 'FAILED')] } });
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        <MemoryRouter initialEntries={['/test-studio?tab=executions']}>
          <List />
        </MemoryRouter>
      </IntlProvider>,
    );
    await waitFor(() => expect(table().findRows()).toHaveLength(2));

    // Column 6: the selection column, then Test run ID, Test set, Files, Profile, Status.
    act(() => table().findColumnSortingArea(6)!.click());
    const shown = table()
      .findRows()
      .map((row) => row.find('button')?.getElement().textContent ?? '');
    // ÉCHEC before TERMINÉE, where the codes (and the run ids) put COMPLETE first.
    expect(shown).toEqual(['run-2-bad', 'run-1-ok']);
  });
});
