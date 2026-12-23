// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio run list loads every run in its date range (#2364), up to the server's
 * ceiling, and pages and filters them in the browser.
 *
 * What has to hold: the request asks for the ceiling rather than a number derived from the
 * page size; a range that reaches the ceiling says so; the filter finds a run on any page,
 * counts its matches and offers to clear itself when nothing matches; a selection survives
 * page changes and filter changes, so a user can find run A, select it, find run B, select
 * it, and compare the two; and the filter is written to the URL and read back from it, a
 * malformed one ignored. The selected runs are listed under the filter, where a run can be
 * deselected and the table narrowed to the selection; a run stays selected when another date
 * range is loaded, and the strip marks it. The matching rules themselves are in runFilter.test.ts.
 */

import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React, { useState } from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, useLocation } from 'react-router';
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
import { shortRunId } from '../SelectedRunsStrip';
import { TEST_RUNS_CEILING } from '../testRunsCeiling';
import { RUN_FILTER_PARAM, serializeRunFilter } from '../runFilter';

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
    // Local time, so a date filter reads the same days in any time zone: run-021 and later
    // fall on the second of January.
    createdAt: new Date(2026, 0, i >= 20 ? 2 : 1, 12, i).toISOString(),
    completedAt: null,
    context: '',
  }));

// A stable array: the list refetches whenever this prop changes identity.
const NO_ACTIVE_RUNS: never[] = [];

/** The location the list last wrote, as the hash router would hold it. */
let currentSearch = '';
const LocationProbe = (): null => {
  currentSearch = useLocation().search;
  return null;
};

const List = (): React.JSX.Element => {
  // The selection lives in the parent, as in TestStudioLayout.
  const [selected, setSelected] = useState<Run[]>([]);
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

const ENTER = 13;

const propertyFilter = () => table().findPropertyFilter()!;

const clearFilter = (): void => {
  const removeAll = propertyFilter().findRemoveAllButton();
  if (removeAll) act(() => removeAll.click());
};

/** Types `text` into the filter and presses Enter: free text, or `Property operator value`. */
const addFilter = (text: string): void => {
  act(() => propertyFilter().setInputValue(text));
  act(() => propertyFilter().findNativeInput().keydown(ENTER));
};

/** Replaces the filter with one free-text token, or clears it for ''. */
const filterFor = (text: string): void => {
  clearFilter();
  if (text) addFilter(text);
};

const goToPage = (page: number): void => {
  act(() => table().findPagination()!.findPageNumberByIndex(page)!.click());
};

const showList = async (count: number, search = '?tab=executions', fields: Record<string, unknown> = {}): Promise<void> => {
  graphql.mockResolvedValue({
    data: {
      getTestRuns: runs(count)
        .reverse()
        .map((run) => ({ ...run, ...fields })),
    },
  });
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[`/test-studio${search}`]}>
        <List />
        <LocationProbe />
      </MemoryRouter>
    </IntlProvider>,
  );
  await waitFor(() => expect(createWrapper(document.body).findTable()).not.toBeNull());
};

const filterInUrl = (): string | null => new URLSearchParams(currentSearch).get(RUN_FILTER_PARAM);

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
    await showList(TEST_RUNS_CEILING - 1, undefined, { listIncomplete: false });
    expect(screen.queryByText(/Showing the newest/)).toBeNull();
    expect(screen.queryByText(/could not be read/)).toBeNull();
  });

  it('says so when the server could not read the whole range, short of the ceiling', async () => {
    await showList(30, undefined, { listIncomplete: true });
    expect(
      screen.getByText('Some runs in this range could not be read, so this list leaves them out. Refresh the list, or narrow the range.'),
    ).toBeTruthy();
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

  it('matches a property with a wildcard, and counts the matches', async () => {
    await showList(25);
    addFilter('Test Run ID = run-01?');
    expect(shownIds()).toEqual([
      'run-019',
      'run-018',
      'run-017',
      'run-016',
      'run-015',
      'run-014',
      'run-013',
      'run-012',
      'run-011',
      'run-010',
    ]);
    expect(propertyFilter().findResultsCount().getElement().textContent).toBe('10 of 25 runs');
  });

  it('filters a date column through the date form', async () => {
    await showList(25);
    // run-021 … run-025 were created on the next day (local time), the rest on the first.
    act(() => propertyFilter().focus());
    act(() => propertyFilter().setInputValue('Created At >= '));
    // The filter's own date field, not the date range dialog's.
    const form = createWrapper(propertyFilter().findDropdown({ expandToViewport: true }).getElement()).findDateInput()!;
    act(() => form.setInputValue('2026/01/02'));
    act(() => propertyFilter().findPropertySubmitButton({ expandToViewport: true })!.click());
    expect(shownIds()).toEqual(['run-025', 'run-024', 'run-023', 'run-022', 'run-021']);
    expect(propertyFilter().findTokens()).toHaveLength(1);
  });

  it('says when nothing matches, and clears the filter from there', async () => {
    await showList(25);
    filterFor('no-such-run');
    expect(table().findEmptySlot()!.getElement().textContent).toContain('No matches');
    act(() => table().findEmptySlot()!.find('button')!.click());
    expect(shownIds()).toHaveLength(10);
    expect(propertyFilter().findTokens()).toHaveLength(0);
    expect(filterInUrl()).toBeNull();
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

describe('downloading the list', () => {
  /** Clicks Download and returns the CSV's data rows' run ids, in file order. */
  const downloadedIds = async (): Promise<string[]> => {
    const blobs: Blob[] = [];
    const createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob);
      return 'blob:test';
    });
    vi.stubGlobal('URL', Object.assign(Object.create(URL), { createObjectURL }));
    try {
      act(() => screen.getByRole('button', { name: 'Download test runs as CSV' }).click());
    } finally {
      vi.unstubAllGlobals();
    }
    expect(blobs).toHaveLength(1);
    const lines = (await blobs[0].text()).split('\n').slice(1);
    return lines.map((line) => line.split(',')[0].replace(/"/g, ''));
  };

  it('exports the runs the filter shows, on every page, not every run loaded', async () => {
    await showList(25);
    addFilter('Test Run ID = run-01?');
    expect(await downloadedIds()).toEqual([
      'run-019',
      'run-018',
      'run-017',
      'run-016',
      'run-015',
      'run-014',
      'run-013',
      'run-012',
      'run-011',
      'run-010',
    ]);
  });

  it('exports every loaded run when nothing is filtered', async () => {
    await showList(25);
    expect(await downloadedIds()).toHaveLength(25);
  });
});

describe('the filter in the URL', () => {
  it('is written to the URL as the user filters, beside the other parameters', async () => {
    await showList(25);
    addFilter('Test Run ID = run-00*');
    const written = filterInUrl();
    expect(written).toBe(
      serializeRunFilter({ operation: 'and', tokens: [], tokenGroups: [{ propertyKey: 'testRunId', operator: '=', value: 'run-00*' }] }),
    );
    expect(new URLSearchParams(currentSearch).get('tab')).toBe('executions');
    clearFilter();
    expect(filterInUrl()).toBeNull();
  });

  it('is read from the URL, so a shared or reloaded link shows the same runs', async () => {
    const shared = serializeRunFilter({
      operation: 'or',
      tokens: [],
      tokenGroups: [
        { propertyKey: 'testRunId', operator: '=', value: 'run-002' },
        { propertyKey: 'testRunId', operator: '=', value: 'run-024' },
      ],
    });
    await showList(25, `?tab=executions&${RUN_FILTER_PARAM}=${encodeURIComponent(shared)}`);
    expect(shownIds()).toEqual(['run-024', 'run-002']);
    expect(propertyFilter().findTokens()).toHaveLength(2);
  });

  it('ignores a malformed filter and takes it out of the URL', async () => {
    await showList(
      25,
      `?tab=executions&${RUN_FILTER_PARAM}=${encodeURIComponent('{"operation":"and","tokenGroups":[{"propertyKey":"nope"}]}')}`,
    );
    expect(shownIds()).toHaveLength(10);
    expect(propertyFilter().findTokens()).toHaveLength(0);
    await waitFor(() => expect(filterInUrl()).toBeNull());
    expect(new URLSearchParams(currentSearch).get('tab')).toBe('executions');
  });
});

// ---------------------------------------------------------------------------
// The selected runs strip
// ---------------------------------------------------------------------------

const strip = () => createWrapper(document.body).find('[role="region"][aria-label="Selected test runs"]');
const tokenLabels = (): string[] =>
  createWrapper(strip()!.getElement())
    .findTokenGroup()!
    .findTokens()
    .map((token) => token.findLabel().getElement().textContent ?? '');
const loadOneDay = (): void => {
  act(() => createWrapper(document.body).findButtonDropdown()!.openDropdown());
  act(() => createWrapper(document.body).findButtonDropdown()!.findItemById('refresh-1d')!.click());
};
const showOnlySelected = (): void => {
  act(() => createWrapper(strip()!.getElement()).findToggle()!.findNativeInput().click());
};

describe('the selected runs', () => {
  it('are listed under the filter in the order they were selected, wherever they are', async () => {
    await showList(25);
    expect(strip()).toBeNull();
    goToPage(3);
    select('run-002');
    goToPage(1);
    select('run-024');
    filterFor('run-013');
    select('run-013');
    expect(tokenLabels()).toEqual(['run-002', 'run-024', 'run-013']);
    expect(strip()!.getElement().textContent).toContain('3 selected');
  });

  it('are deselected by dismissing their token', async () => {
    await showList(25);
    select('run-025');
    select('run-024');
    act(() => createWrapper(strip()!.getElement()).findTokenGroup()!.findToken(1)!.findDismiss().click());
    expect(tokenLabels()).toEqual(['run-024']);
    expect(selectedIds()).toEqual(['run-024']);
    expect(screen.queryByRole('button', { name: /Test Comparison/ })).toBeNull();
  });

  it('can be the only rows shown, pausing the filter, and the list comes back as it was', async () => {
    await showList(25);
    select('run-025');
    addFilter('Test Run ID = run-01?');
    select('run-012');
    goToPage(1);
    showOnlySelected();
    expect(shownIds()).toEqual(['run-025', 'run-012']);
    expect(selectedIds()).toEqual(['run-025', 'run-012']);
    expect(propertyFilter().findTokens()).toHaveLength(1);
    showOnlySelected();
    expect(shownIds()).toEqual([
      'run-019',
      'run-018',
      'run-017',
      'run-016',
      'run-015',
      'run-014',
      'run-013',
      'run-012',
      'run-011',
      'run-010',
    ]);
  });

  it('switch the toggle off when the last one is deselected', async () => {
    await showList(25);
    select('run-025');
    showOnlySelected();
    expect(shownIds()).toEqual(['run-025']);
    act(() => createWrapper(strip()!.getElement()).findTokenGroup()!.findToken(1)!.findDismiss().click());
    expect(strip()).toBeNull();
    expect(shownIds()).toHaveLength(10);
    select('run-020');
    expect(shownIds()).toHaveLength(10);
  });

  it('are counted in the strip, and the heading counts the runs loaded', async () => {
    await showList(25);
    select('run-025');
    select('run-024');
    const header = createWrapper(document.body).findHeader()!;
    expect(header.findHeadingText().getElement().textContent).toBe('Test Results');
    expect(header.findCounter()!.getElement().textContent?.trim()).toBe('(25)');
    expect(header.getElement().textContent).not.toContain('2 of');
  });

  it('stay selected when another range is loaded, and the strip marks the ones it does not hold', async () => {
    await showList(25);
    select('run-025');
    goToPage(3);
    select('run-001');
    // The one-day range no longer holds run-001: select run A, load another range to find
    // run B, select it, compare.
    graphql.mockImplementation(async ({ variables }: { variables: { timePeriodHours?: number } }) => ({
      data: {
        getTestRuns: runs(25)
          .reverse()
          .filter((run) => variables.timePeriodHours !== 24 || run.testRunId !== 'run-001'),
      },
    }));
    loadOneDay();
    await waitFor(() =>
      expect(graphql).toHaveBeenLastCalledWith(expect.objectContaining({ variables: expect.objectContaining({ timePeriodHours: 24 }) })),
    );
    await waitFor(() => expect(createWrapper(document.body).findTable()).not.toBeNull());
    goToPage(3);
    select('run-002');

    expect(tokenLabels()).toEqual(['run-025', 'run-001', 'run-002']);
    const tokens = createWrapper(strip()!.getElement()).findTokenGroup()!.findTokens();
    expect(tokens.map((token) => token.getElement().textContent?.includes('Not in the current date range'))).toEqual([false, true, false]);
    expect(strip()!.getElement().textContent).toContain('1 selected run is outside the current date range');
    expect(screen.queryByText(/deselected/)).toBeNull();

    showOnlySelected();
    expect(shownIds()).toEqual(['run-025', 'run-002', 'run-001']);
    showOnlySelected();

    // Compare resolves runs by id, so the one outside the range goes too.
    act(() => screen.getByRole('button', { name: /Test Comparison \(3\)/ }).click());
    expect(new URLSearchParams(window.location.hash.split('?')[1]).get('testIds')).toBe('run-025,run-001,run-002');
  });

  it('are all listed by the delete confirmation, the ones outside the range too', async () => {
    await showList(25);
    select('run-025');
    graphql.mockImplementation(async ({ variables }: { variables: { timePeriodHours?: number } }) => ({
      data: { getTestRuns: variables.timePeriodHours === 24 ? runs(25).reverse().slice(5) : runs(25).reverse() },
    }));
    loadOneDay();
    await waitFor(() => expect(shownIds()[0]).toBe('run-020'));
    select('run-020');
    act(() => screen.getByRole('button', { name: 'Delete selected test runs' }).click());
    const question = screen.getByText(/Are you sure you want to delete the following test run/);
    const listed = Array.from(question.nextElementSibling!.querySelectorAll('li strong')).map((item) => item.textContent);
    expect(listed).toEqual(['run-025', 'run-020']);
  });
});

describe('a long run id', () => {
  it('is shortened in its token, keeping both ends, and shown whole beneath it', async () => {
    const id = 'quarterly-insurance-claims-regression-suite-20261203-101010';
    await showList(1);
    graphql.mockResolvedValue({ data: { getTestRuns: [{ ...runs(1)[0], testRunId: id }] } });
    loadOneDay();
    await waitFor(() => expect(shownIds()).toEqual([id]));
    select(id);
    const token = createWrapper(strip()!.getElement()).findTokenGroup()!.findToken(1)!;
    expect(token.findLabel().getElement().textContent).toBe(shortRunId(id));
    expect(token.getElement().textContent).toContain(id);
    expect(shortRunId(id)).toBe('quarterly-insuranc…suite-20261203-101010');
    expect(shortRunId(id)).toHaveLength(40);
    expect(shortRunId('invoices-20261203-101010')).toBe('invoices-20261203-101010');
  });
});
