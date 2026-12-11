// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Skip review (formerly Remove from queue), the Admin action that takes production items
 * out of review, not reviewed. What has to hold: the row menu offers it for a waiting or
 * assigned item; the confirmation, the shared reason dialog, explains that the document
 * completes with its machine results and asks for one of the Skip All Reviews reasons
 * and an optional review note; each selected item gets its own skipReviewItem call with
 * the reason and the note; failures are reported by document like the other bulk
 * actions; and the list is reloaded. The queue page offers it to Admins only, as a row
 * and a bulk action.
 */

import React, { useEffect } from 'react';
import { fireEvent, render, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../graphql/generated')>()),
  skipReviewItem: 'skipReviewItem',
}));
const setSuccessMessage = vi.fn();
const setErrorMessage = vi.fn();
vi.mock('../../../contexts/app', () => ({ default: () => ({ setSuccessMessage, setErrorMessage }) }));

import type { ButtonDropdownProps } from '@cloudscape-design/components';
import type { ReviewItem } from '../../../graphql/generated/operation-types';
import { isSkippableQueueItem } from '../../review-bulk/review-menu-items';
import useSupervisorActions from '../use-supervisor-actions';

const item = (objectKey: string, state: string): ReviewItem =>
  ({ objectKey, cycleId: `c-${objectKey}`, state, queue: 'default', profile: 'p' }) as unknown as ReviewItem;

let api: ReturnType<typeof useSupervisorActions> | null = null;
const onChanged = vi.fn();

const Harness = () => {
  const supervisor = useSupervisorActions({ queues: [], onChanged });
  useEffect(() => {
    api = supervisor;
  });
  return supervisor.modals;
};

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const skipDialog = () => {
  const m = createWrapper(document.body)
    .findAllModals()
    .find((w) => w.findHeader().getElement().textContent === 'Skip review');
  if (!m) throw new Error('no Skip review dialog');
  return m;
};

const chooseReason = (value: string) => {
  const select = skipDialog().findContent().findSelect()!;
  React.act(() => select.openDropdown());
  React.act(() => select.selectOptionByValue(value));
};

const adminItems = (i: ReviewItem): ButtonDropdownProps.Item[] =>
  ((api!.menuItems(i)[0] as ButtonDropdownProps.ItemGroup).items ?? []) as ButtonDropdownProps.Item[];

beforeEach(() => {
  document.body.innerHTML = '';
  api = null;
  graphql.mockReset();
  onChanged.mockReset();
  setSuccessMessage.mockReset();
  setErrorMessage.mockReset();
});

describe('Skip review', () => {
  it('is offered for a waiting or assigned item, and not for one being completed', () => {
    render(<Harness />, { wrapper: English });
    for (const state of ['OPEN', 'CLAIMED']) {
      const remove = adminItems(item('a.pdf', state)).find((e) => e.id === 'remove');
      expect(remove?.text).toBe('Skip review…');
      expect(remove?.disabled).toBe(false);
    }
    expect(adminItems(item('a.pdf', 'FINALIZING')).find((e) => e.id === 'remove')?.disabled).toBe(true);
  });

  it('is not offered for a case item, which has no machine results, nor counted by Skip All Reviews', () => {
    render(<Harness />, { wrapper: English });
    const caseItem = { ...item('CASE#C-1#s', 'OPEN'), subject: 'case' } as ReviewItem;
    expect(adminItems(caseItem).map((e) => e.id)).toEqual(['assign', 'unassign', 'move']);
    expect(isSkippableQueueItem(caseItem, true)).toBe(false);
  });

  it('confirms, calls skipReviewItem once per item with the reason and the review note, reports failures and reloads', async () => {
    graphql.mockImplementation(async ({ query, variables }: { query: string; variables: { objectKey: string } }) => {
      if (query !== 'skipReviewItem') throw new Error(`unexpected ${query}`);
      if (variables.objectKey === 'bad.pdf') throw { errors: [{ message: 'INVALID_STATE: the item is FINALIZING' }] };
      return { data: { skipReviewItem: { objectKey: variables.objectKey } } };
    });
    render(<Harness />, { wrapper: English });
    await waitFor(() => expect(api).not.toBeNull());
    const selected = [item('a.pdf', 'OPEN'), item('b.pdf', 'CLAIMED'), item('bad.pdf', 'OPEN'), item('done.pdf', 'FINALIZING')];
    React.act(() => api!.open('remove', selected));

    const dialog = skipDialog();
    expect(dialog.findContent().getElement().textContent).toContain(
      'Each document completes with its machine results and its review status says not reviewed.',
    );
    expect(dialog.findContent().getElement().textContent).toContain('Skip the review of 3 items.');
    chooseReason('Duplicate document');
    React.act(() => dialog.findContent().findTextarea()!.setTextareaValue('  duplicate upload  '));
    fireEvent.click(dialog.findFooter()!.findAllButtons().at(-1)!.getElement());

    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    const calls = graphql.mock.calls.map(([arg]) => arg as { query: string; variables: Record<string, unknown> });
    expect(calls.map((c) => c.variables)).toEqual([
      { objectKey: 'a.pdf', cycleId: 'c-a.pdf', reason: 'Duplicate document', reviewNote: 'duplicate upload' },
      { objectKey: 'b.pdf', cycleId: 'c-b.pdf', reason: 'Duplicate document', reviewNote: 'duplicate upload' },
      { objectKey: 'bad.pdf', cycleId: 'c-bad.pdf', reason: 'Duplicate document', reviewNote: 'duplicate upload' },
    ]);
    expect(setSuccessMessage).toHaveBeenCalledWith('Skipped the review of 2 items.');
    expect(setErrorMessage).toHaveBeenCalledWith(expect.stringMatching(/^Couldn't skip the review of 1 item: bad\.pdf/));
  });

  it('asks for a reason first, and sends no note when none is written', async () => {
    graphql.mockResolvedValue({ data: { skipReviewItem: { objectKey: 'a.pdf' } } });
    render(<Harness />, { wrapper: English });
    await waitFor(() => expect(api).not.toBeNull());
    React.act(() => api!.open('remove', [item('a.pdf', 'OPEN')]));
    fireEvent.click(skipDialog().findFooter()!.findAllButtons().at(-1)!.getElement());
    expect(graphql).not.toHaveBeenCalled();
    expect(skipDialog().findContent().getElement().textContent).toContain('Choose a reason.');

    chooseReason('Review not needed for this document');
    fireEvent.click(skipDialog().findFooter()!.findAllButtons().at(-1)!.getElement());
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(graphql.mock.calls[0][0].variables).toEqual({
      objectKey: 'a.pdf',
      cycleId: 'c-a.pdf',
      reason: 'Review not needed for this document',
      reviewNote: undefined,
    });
  });
});

describe('the queue page', () => {
  const source = readFileSync(resolve(__dirname, '../ReviewQueuePage.tsx'), 'utf8');

  it("offers Skip review in the Admin toolbar's More actions menu", () => {
    const start = source.indexOf('actions={\n            isAdmin ? (');
    expect(start).toBeGreaterThan(-1);
    const adminBranch = source.slice(start, source.indexOf(') : (', start));
    expect(adminBranch).toContain('moreActions([queueGroup, skipGroup])');
    const queueGroup = source.slice(source.indexOf('const queueGroup'), source.indexOf('const onMoreAction'));
    expect(queueGroup).toContain('counted(intl.formatMessage(messages.removeFromQueue), removable.length)');
    expect(source).toContain("id: 'reviewQueues.queuePage.removeFromQueue',\n    defaultMessage: 'Skip review…',");
    expect(source).toContain("else if (id === 'remove') supervisor.open('remove', removable);");
  });

  it('keeps only Assign and Unassign as Admin toolbar buttons', () => {
    const start = source.indexOf('actions={\n            isAdmin ? (');
    const adminBranch = source.slice(start, source.indexOf(') : (', start));
    expect(adminBranch.match(/<Button\b/g)).toHaveLength(2);
    expect(adminBranch).toContain('counted(intl.formatMessage(messages.assignTo), assignable.length)');
    expect(adminBranch).toContain('counted(intl.formatMessage(messages.unassign), unassignable.length)');
  });

  it('gives the row menu the Admin actions only to Admins', () => {
    expect(source).toContain('isAdmin ? supervisor.menuItems(item.reviewItem) : claimMenuItems(item)');
    expect(source).toContain('if (isAdmin && isSupervisorAction(action))');
  });
});
