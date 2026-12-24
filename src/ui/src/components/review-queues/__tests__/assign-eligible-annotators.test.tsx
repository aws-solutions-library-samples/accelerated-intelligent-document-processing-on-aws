// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Assign dialog offers only the Annotators the selected items can go to. The list comes
 * from listAnnotators with the items, which the server answers as reassignReviewItem would
 * decide (listed on the item's queue, with a configuration scope that includes its profile),
 * so an Annotator whose scope leaves an item out is not offered and nothing offered is
 * refused. With nobody eligible the dialog says why. A selection larger than one request is
 * asked about in parts, keeping only who is in every part.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ReviewItem } from '../../../graphql/generated/operation-types';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  app: { setSuccessMessage: vi.fn(), setErrorMessage: vi.fn() },
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../../../contexts/app', () => ({ default: () => state.app }));

import { listEligibleAnnotatorEmails } from '../reviewer-assignment';
import useSupervisorActions from '../use-supervisor-actions';

const item = (objectKey: string): ReviewItem =>
  ({
    objectKey,
    cycleId: '0'.repeat(21),
    queue: 'claims',
    queueProfile: 'profile-a',
    state: 'OPEN',
    subject: 'document',
  }) as unknown as ReviewItem;

const Harness = ({ items }: { items: ReviewItem[] }) => {
  const supervisor = useSupervisorActions({
    queues: [{ id: 'claims', name: 'Claims', eligibleAnnotators: ['a@x.com', 'b@x.com', 'c@x.com'] } as never],
    onChanged: () => undefined,
  });
  return (
    <>
      <button type="button" onClick={() => supervisor.open('assign', items)}>
        open
      </button>
      {supervisor.modals}
    </>
  );
};

/** The Annotator field of the open dialog (the other supervisor dialogs stay hidden). */
const annotatorSelect = () => {
  const modal = createWrapper(document.body)
    .findAllModals()
    .find((m) => m.isVisible());
  return createWrapper(modal!.getElement()).findSelect()!;
};

const optionLabels = async (): Promise<string[]> => {
  const select = annotatorSelect();
  act(() => select.openDropdown());
  return select
    .findDropdown()
    .findOptions()
    .map((o) => o.getElement().textContent ?? '');
};

beforeEach(() => {
  state.graphql.mockReset();
  state.app.setErrorMessage.mockReset();
});

describe('the Assign dialog', () => {
  it('lists only the Annotators the server says the item can go to', async () => {
    // a@x.com and c@x.com are eligible; b@x.com is on the queue but out of scope.
    state.graphql.mockResolvedValue({ data: { listAnnotators: ['a@x.com', 'c@x.com'] } });
    renderWithIntl(<Harness items={[item('doc.pdf')]} />);
    fireEvent.click(screen.getByText('open'));
    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(state.graphql.mock.calls[0][0].variables).toEqual({
      items: [{ objectKey: 'doc.pdf', cycleId: '0'.repeat(21) }],
    });
    await waitFor(async () => expect(await optionLabels()).toEqual(['a@x.com', 'c@x.com']));
  });

  it('says why when no Annotator can take the items', async () => {
    state.graphql.mockResolvedValue({ data: { listAnnotators: [] } });
    renderWithIntl(<Harness items={[item('one.pdf'), item('two.pdf')]} />);
    fireEvent.click(screen.getByText('open'));
    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    const select = annotatorSelect();
    act(() => select.openDropdown());
    await waitFor(() =>
      expect(select.findDropdown().getElement().textContent).toContain(
        "No Annotator can be assigned these items. An Annotator must be listed under Eligible Annotators in the queue's Settings, with a configuration scope in User Management that includes the item's configuration profile.",
      ),
    );
  });

  it('closes the dialog and reports the error when the Annotators cannot be read', async () => {
    state.graphql.mockRejectedValue(new Error('throttled'));
    renderWithIntl(<Harness items={[item('doc.pdf')]} />);
    fireEvent.click(screen.getByText('open'));
    await waitFor(() => expect(state.app.setErrorMessage).toHaveBeenCalled());
    await waitFor(() =>
      expect(
        createWrapper(document.body)
          .findAllModals()
          .some((m) => m.isVisible()),
      ).toBe(false),
    );
  });

  it('asks again for each selection', async () => {
    state.graphql
      .mockResolvedValueOnce({ data: { listAnnotators: ['a@x.com'] } })
      .mockResolvedValueOnce({ data: { listAnnotators: ['c@x.com'] } });
    const { rerender } = renderWithIntl(<Harness items={[item('first.pdf')]} />);
    fireEvent.click(screen.getByText('open'));
    await waitFor(async () => expect(await optionLabels()).toEqual(['a@x.com']));
    rerender(<Harness items={[item('second.pdf')]} />);
    fireEvent.click(screen.getByText('open'));
    await waitFor(async () => expect(await optionLabels()).toEqual(['c@x.com']));
    expect(state.graphql).toHaveBeenCalledTimes(2);
  });
});

describe('listEligibleAnnotatorEmails', () => {
  it('asks about a large selection in parts and keeps who is in every part', async () => {
    state.graphql
      .mockResolvedValueOnce({ data: { listAnnotators: ['a@x.com', 'b@x.com'] } })
      .mockResolvedValueOnce({ data: { listAnnotators: ['b@x.com', 'c@x.com'] } });
    const items = Array.from({ length: 150 }, (_, i) => ({ objectKey: `d${i}.pdf`, cycleId: '0'.repeat(21) }));
    expect(await listEligibleAnnotatorEmails(items)).toEqual(['b@x.com']);
    expect(state.graphql.mock.calls.map((c) => c[0].variables.items.length)).toEqual([100, 50]);
  });
});
