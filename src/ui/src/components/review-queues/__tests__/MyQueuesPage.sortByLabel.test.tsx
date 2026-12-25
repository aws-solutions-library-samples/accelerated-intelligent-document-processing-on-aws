// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Home › Queues: the Source column sorts by the source shown, in the UI's language. In Korean,
 * with the real catalog, a Test Studio queue (테스트 스튜디오) sorts before a Production one
 * (프로덕션), where the stored values (`production`, `test-set`) put Production first.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import ko from '../../../i18n/ko.json';

const { role, fetchMyReviewQueues, listTestSetQueues } = vi.hoisted(() => ({
  role: { canWorkTestSetQueues: false, loading: false },
  fetchMyReviewQueues: vi.fn(),
  listTestSetQueues: vi.fn(),
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../review-api', () => ({ fetchMyReviewQueues: (...a: unknown[]) => fetchMyReviewQueues(...a) }));
vi.mock('../reviewer-assignment', () => ({ listTestSetQueues: (...a: unknown[]) => listTestSetQueues(...a) }));

import MyQueuesPage from '../MyQueuesPage';

const KO = Object.fromEntries(Object.entries(ko as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

describe('Home › Queues in Korean', () => {
  it('sorts the Source column by the source shown', async () => {
    Object.assign(role, { canWorkTestSetQueues: true, loading: false });
    fetchMyReviewQueues.mockResolvedValue({
      queues: [{ name: 'claims', displayName: 'Claims', depth: 2, unclaimed: 1, claimed: 1, claimedByMe: 0 }],
    });
    listTestSetQueues.mockResolvedValue([{ id: 'ts1', name: 'Invoices', fileCount: 3, pendingDocs: 3 }]);
    render(
      <IntlProvider locale="ko" defaultLocale="en" messages={KO}>
        <MyQueuesPage />
      </IntlProvider>,
    );
    await waitFor(() => expect(screen.getByText('Invoices')).toBeTruthy());

    const table = createWrapper(document.body).findTable()!;
    // Column 2: Queue, then Source.
    act(() => table.findColumnSortingArea(2)!.click());
    expect(table.findRows().map((row) => row.find('a')?.getElement().textContent)).toEqual(['Invoices', 'Claims']);
  });
});

describe('Home › Queues in French (Canada)', () => {
  it('lists queues of equal priority by name in the UI language', async () => {
    // French (Canada) orders accents from the end of the word: "côte" before "coté".
    Object.assign(role, { canWorkTestSetQueues: false, loading: false });
    fetchMyReviewQueues.mockResolvedValue({
      queues: [
        { name: 'q1', displayName: 'coté', depth: 1, unclaimed: 1, claimed: 0, claimedByMe: 0 },
        { name: 'q2', displayName: 'côte', depth: 1, unclaimed: 1, claimed: 0, claimedByMe: 0 },
      ],
    });
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={{}} onError={() => undefined}>
        <MyQueuesPage />
      </IntlProvider>,
    );
    await waitFor(() => expect(screen.getByText('côte')).toBeTruthy());
    const table = createWrapper(document.body).findTable()!;
    expect(table.findRows().map((row) => row.find('a')?.getElement().textContent)).toEqual(['côte', 'coté']);
  });
});
