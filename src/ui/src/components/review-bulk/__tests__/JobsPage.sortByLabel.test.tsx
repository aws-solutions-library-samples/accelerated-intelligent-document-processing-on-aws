// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Jobs table's Status and Mode columns sort by the text they show, in the UI's language.
 * In French (Canada), with the real catalog, a RUNNING job ("En cours d'exécution") sorts
 * before a QUEUED one ("Mis en file d'attente"), and a SELECTED job ("Documents
 * sélectionnés") before a PROFILE one ("Par profil"): the stored values put each pair the
 * other way round.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

const { api } = vi.hoisted(() => ({
  api: { listBulkJobs: vi.fn(), getBulkJob: vi.fn(), cancelBulkJob: vi.fn(), deleteBulkJob: vi.fn() },
}));
vi.mock('../bulk-review-api', () => api);
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ setErrorMessage: vi.fn(), setSuccessMessage: vi.fn() }) }));
vi.mock('../../../hooks/use-polling', () => ({ default: () => undefined }));

import JobsPage from '../JobsPage';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const job = (jobId: string, status: string, mode: string) => ({
  jobId,
  jobType: 'SKIP_ALL_REVIEWS',
  kind: 'ASYNC',
  status,
  mode,
  profile: 'claims',
  submittedFrom: null,
  submittedTo: null,
  reason: 'Duplicate document',
  note: null,
  resubmit: false,
  requestedBy: 'rev@example.com',
  total: 1,
  processed: 0,
  counts: [],
  limitReached: false,
  stalled: false,
  error: null,
  createdAt: '2026-01-09T00:00:00.000Z',
  startedAt: null,
  finishedAt: null,
});

// Columns shown: Job ID, Status, Mode.
const STATUS = 2;
const MODE = 3;

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem(
    'jobs-table-preferences',
    JSON.stringify({
      pageSize: 20,
      contentDisplay: [
        { id: 'jobId', visible: true },
        { id: 'status', visible: true },
        { id: 'mode', visible: true },
      ],
    }),
  );
  // brj-1 is QUEUED and PROFILE, brj-2 RUNNING and SELECTED: each pair in code order.
  api.listBulkJobs.mockResolvedValue({ jobs: [job('brj-1', 'QUEUED', 'PROFILE'), job('brj-2', 'RUNNING', 'SELECTED')], nextToken: null });
});

const renderJobs = async () => {
  render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
      <MemoryRouter>
        <JobsPage />
      </MemoryRouter>
    </IntlProvider>,
  );
  await waitFor(() => expect(screen.getByText('brj-2')).toBeInTheDocument());
  return createWrapper().findTable()!;
};

const jobIds = (table: NonNullable<ReturnType<ReturnType<typeof createWrapper>['findTable']>>) =>
  table.findRows().map((row) => row.find('a')?.getElement().textContent);

describe('JobsPage in French (Canada)', () => {
  it('sorts the Status column by the status shown', async () => {
    const table = await renderJobs();
    act(() => table.findColumnSortingArea(STATUS)!.click());
    expect(jobIds(table)).toEqual(['brj-2', 'brj-1']);
  });

  it('sorts the Mode column by the mode shown', async () => {
    const table = await renderJobs();
    act(() => table.findColumnSortingArea(MODE)!.click());
    expect(jobIds(table)).toEqual(['brj-2', 'brj-1']);
  });
});
