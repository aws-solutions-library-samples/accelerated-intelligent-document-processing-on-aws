// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A bulk job's results page when the token for the next page of results is refused
 * (BAD_CURSOR): the results already shown stay, a warning says the rest cannot be
 * loaded, and "Load from the start" loads the first page again.
 */

import React from 'react';
import { act, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const { getBulkJob } = vi.hoisted(() => ({ getBulkJob: vi.fn() }));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../bulk-review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../bulk-review-api')>()),
  getBulkJob: (variables: unknown) => getBulkJob(variables),
}));

import JobDetailPage from '../JobDetailPage';

const job = {
  jobId: 'brj-1',
  jobType: 'SKIP_ALL_REVIEWS',
  kind: 'ASYNC',
  mode: 'SELECTED',
  status: 'SUCCEEDED',
  reason: 'Duplicate document',
  resubmit: true,
  requestedBy: 'rev@example.com',
  createdAt: '2026-11-27T00:00:00.000Z',
  processed: 3,
  total: 3,
  stalled: false,
  limitReached: false,
  counts: [{ outcome: 'SKIPPED', count: 3 }],
};

const page = (nextToken: string | null) => ({
  job,
  results: [{ objectKey: 'a.pdf', outcome: 'SKIPPED', kind: 'none' }],
  nextToken,
});

const findButton = async (name: string): Promise<HTMLElement> => {
  let found: HTMLElement | undefined;
  await waitFor(() => {
    found = Array.from(document.querySelectorAll('button')).find((b) => b.textContent === name);
    expect(found).toBeTruthy();
  });
  return found as HTMLElement;
};

beforeEach(() => {
  getBulkJob.mockReset();
});

describe('the job results page', () => {
  it('keeps the results shown when the next page is refused, and offers to load from the start', async () => {
    getBulkJob.mockResolvedValue(page('pt1.results-token'));
    renderWithIntl(
      <MemoryRouter initialEntries={['/review-bulk/jobs/brj-1']}>
        <Routes>
          <Route path="/review-bulk/jobs/:jobId" element={<JobDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(document.body.textContent).toContain('a.pdf'));

    getBulkJob.mockRejectedValueOnce({ errors: [{ message: 'BAD_CURSOR: nextToken is not valid', errorType: 'BadRequest' }] });
    await act(async () => {
      fireEvent.click(await findButton('Load more'));
    });

    await waitFor(() => expect(document.body.textContent).toContain('The rest of this list can no longer be loaded.'));
    expect(document.body.textContent).toContain('a.pdf');
    expect(getBulkJob).toHaveBeenLastCalledWith(expect.objectContaining({ nextToken: 'pt1.results-token' }));

    getBulkJob.mockResolvedValue(page(null));
    await act(async () => {
      fireEvent.click(await findButton('Load from the start'));
    });

    await waitFor(() => expect(document.body.textContent).not.toContain('The rest of this list can no longer be loaded.'));
    expect(getBulkJob).toHaveBeenLastCalledWith(expect.not.objectContaining({ nextToken: expect.anything() }));
  });
});
