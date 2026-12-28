// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio list of test runs under `fr-CA`, rendered from the marked catalog: every text
 * the page shows comes from the catalog, apart from the runs' own data (ids, set names, profiles,
 * notes), the dates `Intl` formats, and Cloudscape's French built-ins. That covers the version
 * badges beside a set's name, a run with no profile (N/A), and the statuses.
 */

import React, { useState } from 'react';
import { screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

import { formatDateTime } from '../../../i18n/format';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  getTestRuns: 'getTestRuns',
  deleteTests: 'deleteTests',
  abortTestRuns: 'abortTestRuns',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [{ versionName: 'lending' }] }) }));
vi.mock('../TestRunnerStatus', () => ({ default: () => null }));

import TestResultsList from '../TestResultsList';

const CREATED = new Date(2026, 0, 1, 12, 0).toISOString();
const COMPLETED = new Date(2026, 0, 1, 12, 30).toISOString();

const RUNS = [
  {
    testRunId: 'invoices-20260101-120000',
    testSetName: 'invoices',
    testSetVersion: 3,
    status: 'COMPLETE',
    filesCount: 4,
    configVersion: 'lending',
    configRevision: 7,
    createdAt: CREATED,
    completedAt: COMPLETED,
    context: 'baseline run',
  },
  {
    testRunId: 'receipts-20260101-120000',
    testSetName: 'receipts',
    testSetDraftVersion: 2,
    status: 'FAILED',
    filesCount: 1,
    createdAt: CREATED,
    completedAt: COMPLETED,
    context: '',
  },
];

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

/** The runs' own data, as stored or as `Intl` formats it, shown as it is. */
const ALLOWED = [
  ...RUNS.flatMap((r) => [r.testRunId, r.testSetName, r.context]).filter(Boolean),
  'lending',
  ' r7',
  formatDateTime(new Date(CREATED), 'fr-CA'),
  formatDateTime(new Date(COMPLETED), 'fr-CA'),
];

describe('the list of test runs under fr-CA', () => {
  it('takes every text it shows from the catalog', async () => {
    graphql.mockResolvedValue({ data: { getTestRuns: RUNS } });
    renderWithIntl(
      <MemoryRouter initialEntries={['/test-studio?tab=executions']}>
        <List />
      </MemoryRouter>,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    const table = await screen.findByRole('table');
    await waitFor(() => expect(within(table).getAllByRole('row')).toHaveLength(RUNS.length + 1));

    // The published version a run scored, and the open transition of the other.
    expect(table.textContent).toContain('⟦v⟧3');
    expect(table.textContent).toContain('⟦current → v⟧2');
    // A run with no profile, and the statuses as the Status column shows them.
    expect(table.textContent).toContain('⟦N/A⟧');
    expect(table.textContent).toContain('⟦COMPLETE⟧');
    expect(table.textContent).toContain('⟦FAILED⟧');

    // The table with its header, filter, pagination and preferences. The page's dialogs (abort,
    // delete) have tests of their own; the date range dialog is components/common's.
    const list = createWrapper(document.body).findTable()!.getElement();
    expect(textOutsideCatalog(list, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});
