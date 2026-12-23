// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A review item's questionnaire answers on the edit page. What has to hold: an answer
 * that makes a Show when condition fail clears the hidden question's answer at once,
 * and the autosave sends the cleared answers with the revision they were edited from; a
 * STALE_ANSWERS refusal reloads the item and takes its answers; an Admin's first save on
 * an unassigned item assigns it first, and saves nothing when someone else got it;
 * `check` names the visible required questions left unanswered. And the races around
 * the end of a review: a flush that found newer answers says so (Submit must not send
 * answers nobody saw), a reload that fails keeps the answers on screen, nothing is saved
 * once the review has ended, a save pending for one cycle is never sent for the next,
 * and a poll that brings newer answers shows them.
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ReviewItemDetail } from '../../../graphql/generated/operation-types';

const saveAnswers = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../review-queues/review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../review-queues/review-api')>()),
  saveAnswers: (...a: unknown[]) => saveAnswers(...a),
}));

import useReviewAnswers from '../use-review-answers';

const QUESTIONNAIRE = {
  id: 'customer-changes',
  version: 3,
  questions: [
    { key: 'approve_change', label: 'Approve this name change?', type: 'yes_no', required: true },
    {
      key: 'decline_reason',
      label: 'Why not?',
      type: 'choice',
      required: true,
      choices: [{ key: 'name_mismatch', label: "Name doesn't match the account" }],
      show_when: { question: 'approve_change', operator: 'is', values: [false] },
    },
  ],
};

const detailWith = (answers: Record<string, unknown>, revision: number): ReviewItemDetail =>
  ({
    item: { objectKey: 'in/w2.pdf', cycleId: 'c1', state: 'CLAIMED', isMine: true },
    questionnaire: JSON.stringify(QUESTIONNAIRE),
    answers: JSON.stringify(answers),
    answersRevision: revision,
  }) as unknown as ReviewItemDetail;

const ensureAssigned = vi.fn();
const reload = vi.fn();

beforeEach(() => {
  saveAnswers.mockReset().mockImplementation(async (_item, answers, base, drafts) => ({
    revision: (base ?? 0) + 1,
    updatedAt: 'now',
    answers: JSON.stringify(answers),
    drafts: JSON.stringify(drafts),
  }));
  ensureAssigned.mockReset().mockResolvedValue(true);
  reload.mockReset();
});

const mount = (detail: ReviewItemDetail) => renderHook(() => useReviewAnswers({ detail, ensureAssigned, reload, autosaveMs: 5 }));

describe('answering', () => {
  it('clears an answer Show when hides, and autosaves the cleared answers from the revision they were edited from', async () => {
    const { result } = mount(detailWith({ approve_change: false, decline_reason: 'name_mismatch' }, 4));
    expect(result.current.answers).toEqual({ approve_change: false, decline_reason: 'name_mismatch' });

    act(() => result.current.setAnswer('approve_change', true));
    expect(result.current.answers).toEqual({ approve_change: true, decline_reason: null });
    expect(result.current.saveState).toBe('pending');

    await waitFor(() => expect(saveAnswers).toHaveBeenCalledTimes(1));
    expect(saveAnswers.mock.calls[0][0]).toMatchObject({ objectKey: 'in/w2.pdf', cycleId: 'c1' });
    expect(saveAnswers.mock.calls[0].slice(1)).toEqual([{ approve_change: true, decline_reason: null }, 4, {}]);
    await waitFor(() => expect(result.current.saveState).toBe('saved'));

    // The next save names the revision the last one made.
    act(() => result.current.setAnswer('approve_change', false));
    await waitFor(() => expect(saveAnswers).toHaveBeenCalledTimes(2));
    expect(saveAnswers.mock.calls[1][2]).toBe(5);
  });

  it("autosaves an edit of a draft with the answers, beside the item's saved drafts", async () => {
    const { result } = mount({
      ...detailWith({ approve_change: true }, 2),
      drafts: JSON.stringify({ letter: 'Dear clinic', memo: 'Kept' }),
    });
    expect(result.current.drafts).toEqual({ letter: 'Dear clinic', memo: 'Kept' });

    act(() => result.current.setDraft('letter', 'Dear Dr Lee'));
    expect(result.current.saveState).toBe('pending');
    expect(result.current.currentDrafts()).toEqual({ letter: 'Dear Dr Lee', memo: 'Kept' });

    await waitFor(() => expect(saveAnswers).toHaveBeenCalledTimes(1));
    expect(saveAnswers.mock.calls[0].slice(1)).toEqual([{ approve_change: true }, 2, { letter: 'Dear Dr Lee', memo: 'Kept' }]);
    await waitFor(() => expect(result.current.saveState).toBe('saved'));
    expect(result.current.drafts).toEqual({ letter: 'Dear Dr Lee', memo: 'Kept' });
  });

  it('reloads and takes the saved answers when newer ones were saved elsewhere', async () => {
    saveAnswers.mockRejectedValueOnce({ errors: [{ message: 'STALE_ANSWERS: newer answers were saved; reload them' }] });
    reload.mockResolvedValue(detailWith({ approve_change: true }, 9));
    const { result } = mount(detailWith({}, 0));

    act(() => result.current.setAnswer('approve_change', false));
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.answers).toEqual({ approve_change: true }));
    expect(result.current.stale).toBe(true);
  });

  it('saves nothing when an Admin found the item just assigned to someone else', async () => {
    ensureAssigned.mockResolvedValue(false);
    const { result } = mount(detailWith({}, 0));
    act(() => result.current.setAnswer('approve_change', true));
    await waitFor(() => expect(result.current.saveState).toBe('failed'));
    expect(saveAnswers).not.toHaveBeenCalled();
  });

  it('names the visible required questions left unanswered', () => {
    const { result } = mount(detailWith({ approve_change: false }, 1));
    let missing: { label: string }[] = [];
    act(() => {
      ({ missing } = result.current.check());
    });
    expect(missing.map((q) => q.label)).toEqual(['Why not?']);
    expect(result.current.showErrors).toBe(true);
  });

  it('flushes what was typed before the debounce ran', async () => {
    const { result } = renderHook(() => useReviewAnswers({ detail: detailWith({}, 2), ensureAssigned, reload, autosaveMs: 60_000 }));
    act(() => result.current.setAnswer('approve_change', true));
    expect(saveAnswers).not.toHaveBeenCalled();
    await act(() => result.current.flush());
    expect(saveAnswers).toHaveBeenCalledTimes(1);
    expect(result.current.current()).toEqual({ approve_change: true });
  });

  it('reports a flush that found newer answers as stale, with the newer answers on screen', async () => {
    saveAnswers.mockRejectedValueOnce({ errors: [{ message: 'STALE_ANSWERS: newer answers were saved; reload them' }] });
    reload.mockResolvedValue(detailWith({ approve_change: false, decline_reason: 'name_mismatch' }, 9));
    const { result } = renderHook(() => useReviewAnswers({ detail: detailWith({}, 0), ensureAssigned, reload, autosaveMs: 60_000 }));
    act(() => result.current.setAnswer('approve_change', true));
    let outcome = '';
    await act(async () => {
      outcome = await result.current.flush();
    });
    expect(outcome).toBe('stale');
    expect(result.current.current()).toEqual({ approve_change: false, decline_reason: 'name_mismatch' });
  });

  it('keeps the answers on screen, and says they are not saved, when the reload after a stale save fails', async () => {
    saveAnswers.mockRejectedValueOnce({ errors: [{ message: 'STALE_ANSWERS: x' }] });
    reload.mockResolvedValue(null);
    const { result } = mount(detailWith({ approve_change: true }, 3));
    act(() => result.current.setAnswer('approve_change', false));
    await waitFor(() => expect(result.current.stale).toBe(true));
    expect(result.current.answers).toEqual({ approve_change: false });
    expect(result.current.saveState).toBe('failed');
  });

  it('saves nothing once the review has ended, though an answer changed after the last save', async () => {
    const { result, unmount } = renderHook(() =>
      useReviewAnswers({ detail: detailWith({}, 2), ensureAssigned, reload, autosaveMs: 60_000 }),
    );
    act(() => result.current.setAnswer('approve_change', true));
    await act(() => result.current.flush());
    expect(saveAnswers).toHaveBeenCalledTimes(1);
    act(() => result.current.setAnswer('approve_change', false));
    act(() => result.current.settled());
    act(() => result.current.setAnswer('approve_change', true));
    unmount();
    await new Promise((r) => setTimeout(r, 20));
    expect(saveAnswers).toHaveBeenCalledTimes(1);
  });

  it('never sends a save pending for one cycle as a save of the next', async () => {
    let detail = detailWith({ approve_change: true }, 3);
    const { result, rerender } = renderHook(() => useReviewAnswers({ detail, ensureAssigned, reload, autosaveMs: 30 }));
    act(() => result.current.setAnswer('approve_change', false));
    detail = { ...detailWith({}, 0), item: { objectKey: 'in/w2.pdf', cycleId: 'c2', state: 'OPEN', isMine: false } } as never;
    rerender();
    await new Promise((r) => setTimeout(r, 80));
    expect(saveAnswers).not.toHaveBeenCalled();
    expect(ensureAssigned).not.toHaveBeenCalled();
    expect(result.current.answers).toEqual({});
  });

  it('shows newer answers a poll brings, when nothing here is unsaved', () => {
    let detail = detailWith({ approve_change: true }, 3);
    const { result, rerender } = renderHook(() => useReviewAnswers({ detail, ensureAssigned, reload, autosaveMs: 30 }));
    detail = detailWith({ approve_change: false, decline_reason: 'name_mismatch' }, 4);
    rerender();
    expect(result.current.answers).toEqual({ approve_change: false, decline_reason: 'name_mismatch' });
  });

  it('ends a flush stale when the save already in flight finds newer answers, and saves none of them as this person', async () => {
    let refuseFirst: (e: unknown) => void = () => undefined;
    saveAnswers.mockImplementationOnce(
      () =>
        new Promise((_r, refuse) => {
          refuseFirst = refuse;
        }),
    );
    reload.mockResolvedValue(detailWith({ approve_change: false }, 9));
    const { result } = mount(detailWith({}, 0));
    act(() => result.current.setAnswer('approve_change', true));
    // The autosave starts and is still in flight when Submit flushes.
    await waitFor(() => expect(saveAnswers).toHaveBeenCalledTimes(1));
    let outcome = '';
    await act(async () => {
      const flushed = result.current.flush();
      refuseFirst({ errors: [{ message: 'STALE_ANSWERS: newer answers were saved; reload them' }] });
      outcome = await flushed;
    });
    expect(outcome).toBe('stale');
    expect(saveAnswers).toHaveBeenCalledTimes(1);
    expect(result.current.current()).toEqual({ approve_change: false });
  });

  it('ignores a save that finishes for the cycle before', async () => {
    let finishFirst: (v: unknown) => void = () => undefined;
    saveAnswers.mockImplementationOnce(
      () =>
        new Promise((r) => {
          finishFirst = r;
        }),
    );
    let detail = detailWith({ approve_change: true }, 3);
    const { result, rerender } = renderHook(() => useReviewAnswers({ detail, ensureAssigned, reload, autosaveMs: 1 }));
    act(() => result.current.setAnswer('approve_change', false));
    await waitFor(() => expect(saveAnswers).toHaveBeenCalledTimes(1));
    detail = { ...detailWith({}, 0), item: { objectKey: 'in/w2.pdf', cycleId: 'c2', state: 'CLAIMED', isMine: true } } as never;
    rerender();
    await act(async () => {
      finishFirst({ revision: 4, updatedAt: 'now', answers: JSON.stringify({ approve_change: false }) });
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(result.current.answers).toEqual({});
    expect(result.current.saveState).toBe('idle');
  });
});
