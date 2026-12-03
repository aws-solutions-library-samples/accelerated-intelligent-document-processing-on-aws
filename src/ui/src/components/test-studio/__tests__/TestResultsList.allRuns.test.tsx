// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio run list loads every run in its date range (#2364), up to the server's
 * ceiling, and pages and filters them in the browser.
 *
 * What has to hold: the request asks for the ceiling rather than a number derived from the
 * page size; a range that reaches the ceiling says so; the filter finds a run on any page;
 * and a selection survives page changes and filter changes, so a user can find run A, select
 * it, find run B, select it, and compare the two.
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React, { useState } from 'react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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
import { TEST_RUNS_CEILING } from '../testRunsCeiling';

type Run = {
  testRunId: string;
  testSetName: string;
  status: string;
  filesCount: number;
  createdAt: string;
  completedAt: null;
  context: string;
};

/** Runs `run-001` … `run-<count>`, each a minute newer than the last. */
const runs = (count: number): Run[] =>
  Array.from({ length: count }, (_, i) => ({
    testRunId: `run-${String(i + 1).padStart(3, '0')}`,
    testSetName: 'invoices',
    status: 'COMPLETE',
    filesCount: 1,
    createdAt: new Date(Date.UTC(2026, 0, 1, 0, i)).toISOString(),
    completedAt: null,
    context: '',
  }));

// A stable array: the list refetches whenever this prop changes identity.
const NO_ACTIVE_RUNS: never[] = [];

const List = (): React.JSX.Element => {
  // The selection lives in the parent, as in TestStudioLayout.
  const [selected, setSelected] = useState<Run[]>([]);
  return (
    <IntlProvider locale="en" defaultLocale="en">
      <TestResultsList
        timePeriodHours={336}
        setTimePeriodHours={() => undefined}
        selectedItems={selected as never}
        setSelectedItems={setSelected as never}
        activeTestRuns={NO_ACTIVE_RUNS}
        onTestComplete={() => undefined}
      />
    </IntlProvider>
  );
};

const table = () => {
  const t = createWrapper(document.body).findTable();
  if (!t) throw new Error('run table not rendered');
  return t;
};

const shownIds = (): string[] =>
  table()
    .findRows()
    .map((row) => row.find('button')?.getElement().textContent ?? '');
const selectedIds = (): string[] =>
  table()
    .findSelectedRows()
    .map((row) => row.find('button')?.getElement().textContent ?? '');

const select = (id: string): void => {
  const index = shownIds().indexOf(id);
  if (index < 0) throw new Error(`${id} is not on this page`);
  act(() =>
    table()
      .findRowSelectionArea(index + 1)!
      .click(),
  );
};

const filterFor = (text: string): void => {
  act(() => table().findTextFilter()!.findInput().setInputValue(text));
};

const goToPage = (page: number): void => {
  act(() => table().findPagination()!.findPageNumberByIndex(page)!.click());
};

const showList = async (count: number): Promise<void> => {
  graphql.mockResolvedValue({ data: { getTestRuns: runs(count).reverse() } });
  render(<List />);
  await waitFor(() => expect(createWrapper(document.body).findTable()).not.toBeNull());
};

beforeEach(() => {
  graphql.mockReset();
  localStorage.clear();
});

describe('loading the run list', () => {
  it('asks for every run in the range, up to the ceiling', async () => {
    await showList(3);
    expect(graphql).toHaveBeenCalledWith({ query: 'getTestRuns', variables: { timePeriodHours: 336, maxItems: TEST_RUNS_CEILING } });
  });

  it('says so when the range holds more runs than the list loads', async () => {
    await showList(TEST_RUNS_CEILING);
    expect(screen.getByText('Showing the newest 5,000 runs in this range. Narrow the range to see older ones.')).toBeTruthy();
  });

  it('says nothing when every run in the range is listed', async () => {
    await showList(TEST_RUNS_CEILING - 1);
    expect(screen.queryByText(/Showing the newest/)).toBeNull();
  });
});

describe('finding and selecting runs', () => {
  it('finds a run that is not on the current page', async () => {
    await showList(25);
    expect(shownIds()).not.toContain('run-002');
    filterFor('run-002');
    expect(shownIds()).toEqual(['run-002']);
  });

  it('keeps a selection across page changes', async () => {
    await showList(25);
    select('run-025');
    goToPage(3);
    select('run-001');
    goToPage(1);
    expect(selectedIds()).toEqual(['run-025']);
    goToPage(3);
    expect(selectedIds()).toEqual(['run-001']);
    expect(screen.getByRole('button', { name: /Test Comparison \(2\)/ })).toBeTruthy();
  });

  it('keeps a selection across filter changes, so two runs found apart can be compared', async () => {
    await showList(25);
    filterFor('run-003');
    select('run-003');
    filterFor('run-017');
    expect(selectedIds()).toEqual([]);
    select('run-017');
    filterFor('');
    goToPage(1);
    expect(selectedIds()).toEqual(['run-017']);
    goToPage(3);
    expect(selectedIds()).toEqual(['run-003']);
    expect(screen.getByRole('button', { name: /Test Comparison \(2\)/ })).toBeTruthy();
  });
});
