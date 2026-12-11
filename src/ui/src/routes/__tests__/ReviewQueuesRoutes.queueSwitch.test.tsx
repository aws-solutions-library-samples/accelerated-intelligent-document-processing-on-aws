// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Moving from one queue's page to another's, in one session. What has to hold: the
 * second page shows its own queue's items and counts at once, never the first queue's
 * while its next poll is due. The page polls on a timer and keeps what it loaded in
 * component state, so the route remounts it per queue.
 */

import React from 'react';
import { act, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../test-utils/renderWithIntl';

const { fetchQueueItems } = vi.hoisted(() => ({ fetchQueueItems: vi.fn() }));

const queue = (id: string, name: string) => ({
  id,
  name,
  description: '',
  priority: 50,
  checklist: [],
  rejectReasons: [],
  releaseReasons: [],
  timeLimitMinutes: 60,
  eligibleAnnotators: [],
  isDefaultQueue: false,
  enabled: true,
  version: 1,
});
const health = (name: string, displayName: string, unclaimed: number) => ({
  summary: { name, displayName, depth: unclaimed, unclaimed, claimed: 0, inProgress: 0, annotators: 0 },
  reviewers: [],
});
const ITEMS: Record<string, unknown[]> = {
  claims: [
    {
      objectKey: 'in/claim-packet.pdf',
      cycleId: 'c1',
      profile: 'default',
      queue: 'claims',
      priority: 50,
      state: 'OPEN',
      enqueuedAt: '2026-12-09T00:00:00.000Z',
      reasons: [],
      reasonCount: 0,
      isMine: false,
    },
  ],
  preapprovals: [],
};

vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../contexts/app', () => ({ default: () => ({ setSuccessMessage: vi.fn(), setErrorMessage: vi.fn() }) }));
vi.mock('../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: true, loading: false }) }));
vi.mock('../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../../components/genai-idp-top-navigation', () => ({ default: () => null }));
vi.mock('../../components/review-queues/ReviewQueuesLayout', () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('../../components/review-queues/reviewer-assignment', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../components/review-queues/reviewer-assignment')>()),
  listReviewQueues: async () => [queue('claims', 'Claim adjusters'), queue('preapprovals', 'Pre-approval adjusters')],
  getReviewQueueReferences: async () => [],
  listAnnotatorEmails: async () => [],
}));
vi.mock('../../components/review-queues/review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../components/review-queues/review-api')>()),
  fetchQueueItems: (args: { queueName: string }) => fetchQueueItems(args),
  fetchQueuesOverview: async () => ({
    queues: [health('claims', 'Claim adjusters', 2), health('preapprovals', 'Pre-approval adjusters', 0)],
  }),
}));

import { ProductionQueuePage } from '../ReviewQueuesRoutes';

let navigateTo: (path: string) => void = () => undefined;
const Navigator = () => {
  navigateTo = useNavigate();
  return null;
};

const page = () => createWrapper(document.body);
// In page order: the Annotators, the routing rules that use the queue, the items.
const itemsTable = () => page().findAllTables()[2];
const pending = () => page().findKeyValuePairs()!.findItems()[0].findValue()!.getElement().textContent;

beforeEach(() => {
  document.body.innerHTML = '';
  localStorage.clear();
  fetchQueueItems
    .mockReset()
    .mockImplementation(async ({ queueName }: { queueName: string }) => ({ items: ITEMS[queueName], nextToken: null }));
});

describe('moving to another queue’s page', () => {
  it('shows that queue’s items and counts, not the last queue’s', async () => {
    renderWithIntl(
      <MemoryRouter initialEntries={['/review-queues/queues/claims']}>
        <Navigator />
        <Routes>
          <Route path="/review-queues/queues/:queue" element={<ProductionQueuePage />} />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(itemsTable()?.findRows()).toHaveLength(1));
    await waitFor(() => expect(pending()).toBe('2'));

    act(() => navigateTo('/review-queues/queues/preapprovals'));

    expect(document.body.textContent).not.toContain('claim-packet.pdf');
    await waitFor(() => expect(fetchQueueItems).toHaveBeenLastCalledWith(expect.objectContaining({ queueName: 'preapprovals' })));
    await waitFor(() => expect(pending()).toBe('0'));
    expect(itemsTable().findRows()).toHaveLength(0);
    expect(document.body.textContent).not.toContain('claim-packet.pdf');
  });
});
