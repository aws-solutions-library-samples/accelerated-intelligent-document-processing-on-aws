// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio run list under French (Canada), with the real catalog: every column is wide enough for its
 * whole header on one line (the list does not wrap headers), and Compare writes the comparison link as develop
 * did, with the run ids joined by a bare comma.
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

const run = (testRunId: string) => ({
  testRunId,
  testSetName: 'invoices',
  status: 'COMPLETE',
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

const renderList = async () => {
  graphql.mockResolvedValue({ data: { getTestRuns: [run('run-a'), run('run-b')] } });
  render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
      <MemoryRouter initialEntries={['/test-studio?tab=executions']}>
        <List />
      </MemoryRouter>
    </IntlProvider>,
  );
  await waitFor(() => expect(createWrapper(document.body).findTable()?.findRows()).toHaveLength(2));
  return createWrapper(document.body).findTable()!;
};

describe('the run list in French (Canada)', () => {
  it('gives every column the width its whole header needs', async () => {
    const table = await renderList();
    const headers = Array.from(table.getElement().querySelectorAll('thead th')).filter((th) => (th.textContent ?? '').trim() !== '');
    expect(headers.length).toBeGreaterThanOrEqual(8);
    for (const th of headers) {
      const text = (th.textContent ?? '').trim();
      const width = parseFloat((th as HTMLElement).style.width);
      expect(width, `${text} (${(th as HTMLElement).style.width})`).toBeGreaterThanOrEqual(text.length * 8 + 72);
    }
  });

  it('writes the comparison link with the run ids joined by a bare comma', async () => {
    const table = await renderList();
    act(() => table.findRowSelectionArea(1)!.click());
    act(() => table.findRowSelectionArea(2)!.click());
    const compare = Array.from(document.querySelectorAll('button')).find((b) => (b.textContent ?? '').includes('Comparaison des tests (2'));
    expect(compare, 'Compare button').toBeTruthy();
    act(() => compare!.click());
    expect(window.location.hash).toMatch(/^#\/test-studio\?tab=comparison&testIds=run-[ab],run-[ab]&timePeriod=336$/);
  });
});
