// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The page of a case item, a review item about a step of a workflow case. What has to
 * hold: it is titled with the case's title, shows the reason, the workflow's name, the
 * step's title and the due time (the ids on an item created before the names were kept)
 * but not its key, and the questionnaire; it reads no document and shows no editor
 * whatever its queue's settings; an open item
 * offers Claim, which claims it; the holder's answers are autosaved; Submit asks for the
 * ending without reading a run plan or offering Send back or reroute, then completes with
 * the answers; Reject sends its reason and the answers; Release saves the answers first.
 * The content parts its workflow gave it show beside the questionnaire, and the holder's
 * edits of an editable draft are autosaved and sent with Submit.
 */

import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import type { ReviewItem, ReviewItemDetail } from '../../../graphql/generated/operation-types';

const KEY = 'CASE#C-1042#review_dental';
const server: { detail: ReviewItemDetail | null } = { detail: null };
/** The calls that reach the server, in order. */
const order: string[] = [];
const graphql = vi.fn();
const claimItem = vi.fn();
const completeItem = vi.fn();
const rejectItem = vi.fn();
const releaseItem = vi.fn();
const saveAnswers = vi.fn();
const getReviewCompletionPlan = vi.fn();
const setSuccessMessage = vi.fn();
const exit = vi.fn();

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../review-queues/review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../review-queues/review-api')>()),
  fetchReviewItem: async () => server.detail,
  claimItem: (...a: unknown[]) => claimItem(...a),
  completeItem: (...a: unknown[]) => completeItem(...a),
  rejectItem: (...a: unknown[]) => rejectItem(...a),
  releaseItem: (...a: unknown[]) => releaseItem(...a),
  saveAnswers: (...a: unknown[]) => saveAnswers(...a),
}));
vi.mock('../../run-plan/run-plan-api', () => ({ getReviewCompletionPlan: (...a: unknown[]) => getReviewCompletionPlan(...a) }));
vi.mock('../../review-queues/ReviewQueuesLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('../SectionEditor', () => ({ default: () => <div data-testid="editor" /> }));
vi.mock('../../document-viewer/FileViewer', () => ({ default: () => <div data-testid="file-viewer" /> }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: false, isQueueWorker: true }) }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ setErrorMessage: vi.fn(), setSuccessMessage }) }));
vi.mock('../use-edit-exit', () => ({ default: () => exit, useLeavePath: () => (queuePath: string) => queuePath }));

import CaseItemEdit from '../CaseItemEdit';
import { barButtonLabels } from './edit-bar';

/** What a workflow gives a case item: why, the bill's lines, a quote, a draft letter and the bill. */
const PARTS = [
  { type: 'reason', data: { text: 'Dental cleaning, $95: no rule covers it' } },
  { type: 'line_items', data: { items: [{ description: 'Dental prophylaxis', amount: '95.00', highlight: true }] } },
  { type: 'citation', data: { title: "The customer's attestation", text: 'Biscuit ate a sock.', source: 'Claim packet' } },
  { type: 'draft', data: { name: 'letter', label: 'Letter to the clinic', text: 'Dear clinic', editable: true } },
  { type: 'document', data: { key: 'claims/C-1042/bill.pdf', label: 'Vet bill' } },
];

const QUESTIONNAIRE = {
  id: 'adjusters',
  version: 2,
  questions: [{ key: 'covered', label: 'Is the line covered?', type: 'yes_no', required: true }],
};

const detailFor = (item: Partial<ReviewItem> = {}, over: Partial<ReviewItemDetail> = {}): ReviewItemDetail =>
  ({
    item: {
      objectKey: KEY,
      cycleId: 'c1',
      queue: 'adjusters',
      state: 'CLAIMED',
      ownerEmail: 'adjuster@example.com',
      isMine: true,
      subject: 'case',
      case: {
        workflowId: 'pet-reimbursement',
        workflowName: 'Pet reimbursement',
        stepId: 'review_dental',
        stepTitle: 'An adjuster decides the dental line',
        title: 'Pet claim C-1042: dental line',
        reason: 'Dental cleaning, $95: no rule covers it',
        dueAt: '2026-12-09T17:00:00Z',
      },
      ...item,
    },
    rejectReasons: ['Not a covered pet'],
    releaseReasons: ['Out of time'],
    acceptedReasons: [],
    reroutedReasons: [{ key: 'vet', label: 'Ask the vet', target: 'vets' }],
    questionnaire: JSON.stringify(QUESTIONNAIRE),
    // Queue settings that show a document's item its document; a case item has none.
    extractedData: 'hidden',
    documentPages: 'shown',
    answers: null,
    answersRevision: 0,
    ...over,
  }) as unknown as ReviewItemDetail;

const renderPage = async () => {
  renderWithIntl(
    <MemoryRouter initialEntries={['/review-queues/cases/CASE%23C-1042%23review_dental?from=queues']}>
      <CaseItemEdit objectKey={KEY} />
    </MemoryRouter>,
  );
  await screen.findByText('Pet claim C-1042: dental line', { exact: false });
};

const page = () => createWrapper(document.body);
const barButton = (text: string) =>
  page()
    .findHeader()!
    .findActions()!
    .findAllButtons()
    .find((b) => b.getElement().textContent === text)!;
const dialog = () =>
  page()
    .findAllModals()
    .find((m) => m.isVisible())!;
const dialogButton = (text: string) =>
  dialog()
    .findFooter()!
    .findAllButtons()
    .find((b) => b.getElement().textContent === text)!;
const chooseReason = async (reason: string) => {
  await waitFor(() => expect(dialog()).toBeDefined());
  act(() => dialog().findContent().findSelect()!.openDropdown());
  act(() => dialog().findContent().findSelect()!.selectOptionByValue(reason));
};
const answerCovered = (value: 'true' | 'false') => act(() => page().findRadioGroup()!.findInputByValue(value)!.click());
/** The values of the Review information panel: the workflow, the step and the due time. */
const information = () =>
  page()
    .findKeyValuePairs()!
    .findItems()
    .map((i) => i.findValue()!.getElement().textContent);

beforeEach(() => {
  document.body.innerHTML = '';
  vi.resetAllMocks();
  order.length = 0;
  saveAnswers.mockImplementation(async (_item, answers, base, drafts) => {
    order.push('saveReviewAnswers');
    return { revision: (base ?? 0) + 1, updatedAt: 'now', answers: JSON.stringify(answers), drafts: JSON.stringify(drafts) };
  });
  releaseItem.mockImplementation(async () => order.push('releaseReviewItem'));
  server.detail = detailFor();
});

describe('a case item', () => {
  it('shows its case and questionnaire with no document, and Claim lets an open one be answered', async () => {
    server.detail = detailFor({ state: 'OPEN', isMine: false, ownerEmail: null });
    claimItem.mockImplementation(async () => {
      server.detail = detailFor();
    });
    await renderPage();
    const text = document.body.textContent ?? '';
    for (const shown of ['Dental cleaning, $95: no rule covers it', 'Is the line covered?']) expect(text).toContain(shown);
    expect(page().findHeader()!.findHeadingText().getElement().textContent).toBe('Pet claim C-1042: dental line (Waiting)');
    expect(information()).toEqual(['Pet reimbursement', 'An adjuster decides the dental line', expect.stringContaining('2026')]);
    // The key names no document, so it is not shown.
    expect(text).not.toContain('CASE#');
    expect(screen.queryByTestId('editor')).toBeNull();
    expect(screen.queryByTestId('file-viewer')).toBeNull();
    expect(graphql).not.toHaveBeenCalled();
    expect(barButtonLabels()).toEqual(['Refresh', 'Claim']);
    expect(page().findRadioGroup()).toBeNull();
    fireEvent.click(barButton('Claim').getElement());
    await waitFor(() => expect(barButtonLabels()).toEqual(['Refresh', 'Release', 'Reject', 'Submit']));
    expect(claimItem).toHaveBeenCalledWith(expect.objectContaining({ objectKey: KEY, cycleId: 'c1' }));
    expect(setSuccessMessage).toHaveBeenCalledWith('Claimed Pet claim C-1042: dental line. It is in Home › Tasks.');
    expect(page().findRadioGroup()).not.toBeNull();
  });

  it('shows the workflow and step ids of an item created before their names were kept', async () => {
    const { workflowName, stepTitle, ...older } = detailFor().item.case!;
    expect([workflowName, stepTitle]).not.toContain(undefined);
    server.detail = detailFor({ case: older });
    await renderPage();
    expect(information()).toEqual(['pet-reimbursement', 'review_dental', expect.stringContaining('2026')]);
  });

  it("autosaves the holder's answers", async () => {
    await renderPage();
    answerCovered('true');
    expect(saveAnswers).not.toHaveBeenCalled();
    // AUTOSAVE_MS after the last answer.
    await waitFor(() => expect(saveAnswers).toHaveBeenCalledWith(expect.objectContaining({ objectKey: KEY }), { covered: true }, 0, {}), {
      timeout: 4000,
    });
  }, 10000);

  it('Submit asks for the ending with no run plan and no Send back or reroute, then completes with the answers', async () => {
    server.detail = detailFor({}, { answers: JSON.stringify({ covered: true }), answersRevision: 1 });
    await renderPage();
    fireEvent.click(barButton('Submit').getElement());
    await waitFor(() => expect(dialog()?.findHeader().getElement().textContent).toBe('Finish the review'));
    expect(dialog().getElement().textContent).toContain('Your answers go back to the workflow, which continues with them.');
    expect(dialog().findContent().findRadioGroup()!.findInputByValue('send-back')).toBeNull();
    expect(dialog().findContent().findRadioGroup()!.findInputByValue('reroute')).toBeNull();
    act(() => dialogButton('Complete review').click());
    await waitFor(() => expect(exit).toHaveBeenCalled());
    expect(getReviewCompletionPlan).not.toHaveBeenCalled();
    expect(completeItem).toHaveBeenCalledWith(expect.objectContaining({ objectKey: KEY, cycleId: 'c1' }), {
      ending: { result: 'accepted', reason: undefined, reviewNote: undefined },
      answers: { covered: true },
      drafts: {},
    });
    expect(exit).toHaveBeenCalledWith({
      to: '/review-queues/queues/adjusters',
      message: 'Pet claim C-1042: dental line was submitted.',
      workItemId: `p:${KEY}`,
    });
  });

  it('Reject sends its reason and the answers given', async () => {
    server.detail = detailFor({}, { answers: JSON.stringify({ covered: false }), answersRevision: 1 });
    await renderPage();
    fireEvent.click(barButton('Reject').getElement());
    await chooseReason('Not a covered pet');
    expect(dialog().findHeader().getElement().textContent).toBe('Reject this item');
    act(() => dialogButton('Reject').click());
    await waitFor(() => expect(rejectItem).toHaveBeenCalledTimes(1));
    expect(rejectItem.mock.calls[0].slice(1)).toEqual(['Not a covered pet', undefined, { covered: false }, {}]);
    await waitFor(() =>
      expect(exit).toHaveBeenCalledWith(expect.objectContaining({ message: 'Pet claim C-1042: dental line was rejected.' })),
    );
  });

  it('shows its content parts beside the questionnaire, with the reason once', async () => {
    server.detail = detailFor({}, { content: JSON.stringify(PARTS) });
    await renderPage();
    const text = document.body.textContent ?? '';
    for (const shown of ['Dental prophylaxis', '95.00', "The customer's attestation", 'Biscuit ate a sock.', 'Vet bill'])
      expect(text).toContain(shown);
    expect(text.split('Dental cleaning, $95: no rule covers it')).toHaveLength(2);
    expect(screen.getByTestId('file-viewer')).toBeTruthy();
    expect(page().findTextarea()!.getTextareaValue()).toBe('Dear clinic');
  });

  it("autosaves the holder's edit of a draft and sends it with Submit", async () => {
    server.detail = detailFor({}, { content: JSON.stringify(PARTS), answers: JSON.stringify({ covered: true }), answersRevision: 1 });
    await renderPage();
    act(() => page().findTextarea()!.setTextareaValue('Dear Dr Lee'));
    await waitFor(() => expect(saveAnswers).toHaveBeenCalledWith(expect.anything(), { covered: true }, 1, { letter: 'Dear Dr Lee' }), {
      timeout: 4000,
    });
    fireEvent.click(barButton('Submit').getElement());
    await waitFor(() => expect(dialog()?.findHeader().getElement().textContent).toBe('Finish the review'));
    act(() => dialogButton('Complete review').click());
    await waitFor(() => expect(completeItem).toHaveBeenCalledTimes(1));
    expect(completeItem.mock.calls[0][1]).toMatchObject({ answers: { covered: true }, drafts: { letter: 'Dear Dr Lee' } });
  }, 10000);

  it('shows a submitted item its edits as recorded, and nothing to edit', async () => {
    const result = {
      queue: 'adjusters',
      outcome: 'complete',
      answers: { covered: true },
      content: PARTS,
      drafts: { letter: 'Dear Dr Lee' },
    };
    server.detail = detailFor({ state: 'COMPLETE', isMine: false }, { content: JSON.stringify(PARTS), result: JSON.stringify(result) });
    await renderPage();
    expect(page().findTextarea()).toBeNull();
    expect(screen.getByText('Dear Dr Lee')).toBeTruthy();
    expect(document.body.textContent).not.toContain('What the item showed');
  });

  it('Release saves the latest answers first, then gives the item back', async () => {
    await renderPage();
    answerCovered('false');
    fireEvent.click(barButton('Release').getElement());
    await chooseReason('Out of time');
    act(() => dialogButton('Release').click());
    await waitFor(() => expect(releaseItem).toHaveBeenCalledTimes(1));
    expect(order).toEqual(['saveReviewAnswers', 'releaseReviewItem']);
    expect(releaseItem.mock.calls[0].slice(1)).toEqual(['Out of time', undefined]);
  });
});
