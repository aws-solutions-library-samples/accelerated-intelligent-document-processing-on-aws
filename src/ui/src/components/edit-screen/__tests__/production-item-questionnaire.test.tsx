// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The edit screen on a production item whose queue has a questionnaire or shows less
 * than the editor. What has to hold: the finishing button reads Submit when the item has
 * a questionnaire or its extracted data isn't Edit, and Process Changes otherwise;
 * Submit with a required question unanswered is held, naming the questions, and opens
 * nothing; with them answered it completes with the answers; the service's
 * ANSWERS_INVALID refusal names the questions; View only shows the fields read-only
 * with no Save and no regrouping; Hidden shows the document and no fields; Document
 * pages Not shown shows neither, only the questionnaire and the reasons; Reject sends
 * the answers given; and a submitted item shows its result, read-only, with the
 * versions it recorded, beside the earlier results of the document.
 */

import React, { useCallback, useState } from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import type { ReviewItem, ReviewItemDetail } from '../../../graphql/generated/operation-types';

const server: { detail: ReviewItemDetail | null } = { detail: null };
const complete = vi.fn();
const rejectItem = vi.fn();
const releaseItem = vi.fn();
const sendBackItem = vi.fn();
/** The calls that reach the server, in order. */
const order: string[] = [];
const saveAnswers = vi.fn();
const getReviewCompletionPlan = vi.fn();
const setErrorMessage = vi.fn();
const exit = vi.fn();
type EditorProps = { isReadOnly: boolean; regroup?: unknown };

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../production-item-edit-adapter', () => ({
  AUTOSAVE_MS: 2000,
  useProductionItemEdit: () => {
    const [detail, setDetail] = useState<ReviewItemDetail | null>(server.detail);
    const reload = useCallback(async () => {
      setDetail(server.detail);
      return server.detail;
    }, []);
    return {
      detail,
      loadError: null,
      reload,
      pages: [],
      pagesLoading: false,
      sections: [{ sectionId: '1', documentClass: 'W2', resultUri: 's3://b/r', draftUri: null, pageIds: [] }],
      documentSections: [],
      refreshDocument: vi.fn(),
      summaryReportUri: null,
      ruleValidationResultUri: null,
      evaluationStatus: null,
      documentReviewHistory: [],
      reloadToken: 0,
      loadSection: vi.fn(),
      saveSection: vi.fn(),
      complete: (...a: unknown[]) => complete(...a),
    };
  },
}));
vi.mock('../../review-queues/ReviewQueuesLayout', () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('../SectionEditor', () => ({
  default: (props: EditorProps) => {
    return <div data-testid="editor" data-readonly={String(props.isReadOnly)} data-regroup={String(!!props.regroup)} />;
  },
}));
vi.mock('../../document-viewer/FileViewer', () => ({
  default: ({ objectKey }: { objectKey: string }) => <div data-testid="file-viewer">{objectKey}</div>,
}));
vi.mock('../../review-queues/ReviewTaskContext', () => ({ default: () => <div data-testid="reasons" /> }));
vi.mock('../../review-queues/review-api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../review-queues/review-api')>()),
  claimItem: vi.fn(),
  releaseItem: (...a: unknown[]) => releaseItem(...a),
  takeOverItem: vi.fn(),
  rejectItem: (...a: unknown[]) => rejectItem(...a),
  sendBackItem: (...a: unknown[]) => sendBackItem(...a),
  saveAnswers: (...a: unknown[]) => saveAnswers(...a),
}));
vi.mock('../../run-plan/run-plan-api', () => ({ getReviewCompletionPlan: (...a: unknown[]) => getReviewCompletionPlan(...a) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: false, isAnnotator: true, isReviewer: false, canWrite: false, isQueueWorker: true }),
}));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ setErrorMessage, setSuccessMessage: vi.fn() }) }));
vi.mock('../use-edit-exit', () => ({ default: () => exit, useLeavePath: () => (queuePath: string) => queuePath }));
vi.mock('../../../hooks/use-page-thumbnails', () => ({ default: () => ({ urls: {}, failure: null }) }));

import ProductionItemEdit from '../ProductionItemEdit';
import { barButtonLabels } from './edit-bar';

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
    { key: 'customer_note', label: 'Note for the customer', type: 'text' },
  ],
};

const detailFor = (over: Partial<ReviewItemDetail> = {}, item: Partial<ReviewItem> = {}): ReviewItemDetail =>
  ({
    item: {
      objectKey: 'in/w2.pdf',
      cycleId: 'c1',
      profile: 'default',
      queue: 'customer-changes',
      priority: 50,
      state: 'CLAIMED',
      ownerEmail: 'ann@example.com',
      isMine: true,
      claimedAt: null,
      reasonCount: 0,
      ...item,
    },
    queueName: 'Customer changes',
    sections: [],
    checklist: [],
    rejectReasons: ['Illegible'],
    releaseReasons: ['Out of time'],
    acceptedReasons: [],
    reroutedReasons: [],
    claimCap: 10,
    myClaimCount: 0,
    history: [],
    canClaim: false,
    questionnaire: JSON.stringify(QUESTIONNAIRE),
    extractedData: 'edit',
    documentPages: 'shown',
    answers: null,
    answersRevision: 0,
    result: null,
    earlierResults: null,
    ...over,
  }) as unknown as ReviewItemDetail;

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const renderScreen = () =>
  render(
    <MemoryRouter initialEntries={['/documents/in%2Fw2.pdf/edit']}>
      <ProductionItemEdit objectKey="in/w2.pdf" />
    </MemoryRouter>,
    { wrapper: English },
  );

const page = () => createWrapper(document.body);
const barButton = (text: string) =>
  page()
    .findHeader()!
    .findActions()!
    .findAllButtons()
    .find((b) => b.getElement().textContent === text);
const completion = () =>
  page()
    .findAllModals()
    .find((m) => m.isVisible() && m.findHeader().getElement().textContent === 'Finish the review');
const field = (label: string) =>
  page()
    .findAllFormFields()
    .find((f) => f.findLabel()?.getElement().textContent?.startsWith(label));
const errorAlerts = () =>
  page()
    .findAllAlerts()
    .filter(
      (a) =>
        a.getElement().querySelector('[class*="type-error"]') || /Answer the required|not accepted/.test(a.getElement().textContent ?? ''),
    )
    .map((a) => a.findContent().getElement().textContent);

beforeEach(() => {
  document.body.innerHTML = '';
  for (const f of [complete, rejectItem, releaseItem, sendBackItem, saveAnswers, getReviewCompletionPlan, setErrorMessage, exit])
    f.mockReset();
  order.length = 0;
  releaseItem.mockImplementation(async () => {
    order.push('releaseReviewItem');
  });
  sendBackItem.mockResolvedValue(undefined);
  complete.mockResolvedValue(undefined);
  rejectItem.mockResolvedValue(undefined);
  saveAnswers.mockImplementation(async (_i, answers, base) => {
    order.push('saveReviewAnswers');
    return {
      revision: (base ?? 0) + 1,
      updatedAt: 'now',
      answers: JSON.stringify(answers),
    };
  });
  getReviewCompletionPlan.mockResolvedValue({ complete: null, sendBack: null });
  server.detail = detailFor();
});

describe('the finishing button', () => {
  it.each([
    ['no questionnaire, extracted data Edit', { questionnaire: null }, 'Process Changes'],
    ['a questionnaire', {}, 'Submit'],
    ['no questionnaire, extracted data View only', { questionnaire: null, extractedData: 'view_only' }, 'Submit'],
    ['no questionnaire, extracted data Hidden', { questionnaire: null, extractedData: 'hidden' }, 'Submit'],
  ])('reads %s -> %s', (_name, over, label) => {
    server.detail = detailFor(over as Partial<ReviewItemDetail>);
    renderScreen();
    const labels = barButtonLabels();
    expect(labels.at(-1)).toBe(label);
    expect(labels).not.toContain(label === 'Submit' ? 'Process Changes' : 'Submit');
  });
});

describe('submitting', () => {
  it('holds Submit while a required question is unanswered, naming it, then completes with the answers', async () => {
    renderScreen();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(errorAlerts()).toContain('Answer the required questions before submitting: Approve this name change?'));
    expect(completion()).toBeUndefined();
    expect(field('Approve this name change?')!.findError()!.getElement().textContent).toBe('Answer this question.');

    // No: Why not? appears, required too.
    act(() => field('Approve this name change?')!.findControl()!.findRadioGroup()!.findInputByValue('false')!.click());
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(errorAlerts()).toContain('Answer the required questions before submitting: Why not?'));

    // Yes: Why not? is hidden and no longer required.
    act(() => field('Approve this name change?')!.findControl()!.findRadioGroup()!.findInputByValue('true')!.click());
    expect(field('Why not?')).toBeUndefined();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() =>
      completion()!
        .findFooter()!
        .findAllButtons()
        .find((b) => b.getElement().textContent === 'Complete review')!
        .click(),
    );
    await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
    expect(complete).toHaveBeenCalledWith(expect.objectContaining({ result: 'accepted' }), { approve_change: true });
    await waitFor(() => expect(exit).toHaveBeenCalled());
  });

  it('names the questions the service refused, and marks them', async () => {
    complete.mockRejectedValueOnce({
      errors: [{ message: 'ANSWERS_INVALID: the answers are not valid: customer_note (longer than 10 characters)' }],
    });
    server.detail = detailFor({ answers: JSON.stringify({ approve_change: true }), answersRevision: 1 });
    renderScreen();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() =>
      completion()!
        .findFooter()!
        .findAllButtons()
        .find((b) => b.getElement().textContent === 'Complete review')!
        .click(),
    );
    await waitFor(() =>
      expect(setErrorMessage).toHaveBeenCalledWith(
        'Failed to submit the review: These answers were not accepted: Note for the customer (longer than 10 characters)',
      ),
    );
    expect(field('Note for the customer')!.findError()!.getElement().textContent).toBe('Not accepted: longer than 10 characters');
  });

  it('sends the answers given with a Reject', async () => {
    server.detail = detailFor({ answers: JSON.stringify({ approve_change: false }), answersRevision: 1 });
    renderScreen();
    fireEvent.click(barButton('Reject')!.getElement());
    const modal = await waitFor(() => {
      const m = page()
        .findAllModals()
        .find((x) => x.isVisible());
      expect(m).toBeDefined();
      return m!;
    });
    act(() => modal.findContent().findSelect()!.openDropdown());
    act(() => modal.findContent().findSelect()!.selectOptionByValue('Illegible'));
    act(() =>
      modal
        .findFooter()!
        .findAllButtons()
        .find((b) => b.getElement().textContent === 'Reject')!
        .click(),
    );
    await waitFor(() => expect(rejectItem).toHaveBeenCalledTimes(1));
    expect(rejectItem.mock.calls[0].slice(1)).toEqual(['Illegible', undefined, { approve_change: false }]);
  });
});

describe('what the item shows', () => {
  it('View only: the fields read-only, with no Save and no regrouping', () => {
    server.detail = detailFor({ extractedData: 'view_only' });
    renderScreen();
    expect(screen.getByTestId('editor').getAttribute('data-readonly')).toBe('true');
    expect(screen.getByTestId('editor').getAttribute('data-regroup')).toBe('false');
    expect(barButtonLabels()).not.toContain('Save');
    expect(document.body.textContent).toContain("The extracted data can't be changed in this queue.");
    expect(field('Approve this name change?')).toBeDefined();
  });

  it('Edit: the fields editable, with regrouping', () => {
    server.detail = detailFor({ extractedData: 'edit' });
    renderScreen();
    expect(screen.getByTestId('editor').getAttribute('data-readonly')).toBe('false');
    expect(screen.getByTestId('editor').getAttribute('data-regroup')).toBe('true');
  });

  it('Hidden: the document, and no fields', () => {
    server.detail = detailFor({ extractedData: 'hidden' });
    renderScreen();
    expect(screen.queryByTestId('editor')).toBeNull();
    expect(screen.getByTestId('file-viewer').textContent).toBe('in/w2.pdf');
    expect(field('Approve this name change?')).toBeDefined();
  });

  it('Document pages Not shown: only the questionnaire and the reasons', () => {
    server.detail = detailFor({ documentPages: 'not_shown' });
    renderScreen();
    expect(screen.queryByTestId('editor')).toBeNull();
    expect(screen.queryByTestId('file-viewer')).toBeNull();
    expect(screen.getByTestId('reasons')).toBeTruthy();
    expect(field('Approve this name change?')).toBeDefined();
    // No Edit | View switch: there is nothing to switch between.
    expect(page().findHeader()!.findActions()!.findSegmentedControl()).toBeNull();
  });

  it('a submitted item: its result read-only, with the versions it recorded, and the earlier results', () => {
    server.detail = detailFor(
      {
        result: JSON.stringify({
          queue: 'customer-changes',
          cycle_id: 'c1',
          content: [{ type: 'document', key: 'in/w2.pdf', version: '3HL4kq', sections: [{ id: '1', data_version: 'Lz8vQ2' }] }],
          questionnaire: { id: 'customer-changes', version: 3 },
          outcome: 'complete',
          submitted_by: { user: 'ann@example.com', kind: 'person', via: 'web_ui' },
          submitted_at: '2026-11-12T10:42:08Z',
          answers: { approve_change: false, decline_reason: 'name_mismatch', customer_note: '<b>Rivera-Chan</b>' },
          labels: { decline_reason: "Name doesn't match the account" },
        }),
        earlierResults: JSON.stringify([
          {
            result: {
              queue: 'data-check',
              cycle_id: 'c0',
              content: [],
              questionnaire: { id: 'data-check', version: 1 },
              outcome: 'complete',
              submitted_by: { user: 'bob@example.com', kind: 'person', via: 'api' },
              submitted_at: '2026-11-11T09:00:00Z',
              answers: { data_ok: true, data_note: '<img src=x onerror="alert(1)">' },
              labels: {},
            },
            notes: [
              { at: '2026-11-11T08:59:00Z', event: 'released', actor: 'carl@example.com', note: 'Needs a specialist' },
              { at: '2026-11-11T08:59:30Z', event: 'released', actor: 'dee@example.com', note: '<b>bold</b> **not bold**' },
            ],
          },
        ]),
      },
      { state: 'COMPLETE', isMine: false },
    );
    renderScreen();
    const text = document.body.textContent ?? '';
    expect(text).toContain('Submitted result');
    expect(text).toContain('in/w2.pdf, version 3HL4kq');
    expect(text).toContain('Section 1: extracted data version Lz8vQ2');
    expect(text).toContain('Web UI');
    expect(field('Why not?')!.findControl()!.getElement().textContent).toBe("Name doesn't match the account");
    expect(field('Note for the customer')!.findControl()!.getElement().textContent).toBe('<b>Rivera-Chan</b>');
    expect(document.body.querySelector('b')).toBeNull();
    expect(text).toContain('Earlier result (1)');
    // The note's event is named as the review history names it, and notes and answers are plain text.
    expect(text).toContain('carl@example.com (Released): Needs a specialist');
    expect(text).toContain('dee@example.com (Released): <b>bold</b> **not bold**');
    expect(text).toContain('<img src=x onerror="alert(1)">');
    expect(document.body.querySelector('img, strong')).toBeNull();
    expect(page().findAllRadioGroups()).toHaveLength(0);
  });

  it('Document pages Not shown with nothing to ask: says so', () => {
    server.detail = detailFor({ documentPages: 'not_shown', questionnaire: null });
    renderScreen();
    expect(document.body.textContent).toContain('This queue shows no document pages, and this item has no questions to answer.');
  });
});

/** Press a button of the open dialog. */
const dialogButton = (text: string) =>
  page()
    .findAllModals()
    .find((m) => m.isVisible())!
    .findFooter()!
    .findAllButtons()
    .find((b) => b.getElement().textContent === text)!;
const answerYes = () => act(() => field('Approve this name change?')!.findControl()!.findRadioGroup()!.findInputByValue('true')!.click());

describe('the end of a review', () => {
  it('does not submit when the last save found newer answers: they are shown, and nothing is sent', async () => {
    saveAnswers.mockRejectedValueOnce({ errors: [{ message: 'STALE_ANSWERS: newer answers were saved; reload them' }] });
    renderScreen();
    answerYes();
    // Reloading brings someone else's answers.
    server.detail = detailFor({ answers: JSON.stringify({ approve_change: false }), answersRevision: 4 });
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() => dialogButton('Complete review').click());
    await waitFor(() =>
      expect(setErrorMessage).toHaveBeenCalledWith(expect.stringContaining('Newer answers to this questionnaire were saved')),
    );
    expect(complete).not.toHaveBeenCalled();
    expect(field('Approve this name change?')!.findControl()!.findRadioGroup()!.findInputByValue('false')!.getElement().checked).toBe(true);
  });

  it('does not let an answer change while Submit runs, and saves nothing after it', async () => {
    let finish: () => void = () => undefined;
    complete.mockImplementation(() => new Promise<void>((r) => (finish = r)));
    server.detail = detailFor({ answers: JSON.stringify({ approve_change: true }), answersRevision: 1 });
    const { unmount } = renderScreen();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() => dialogButton('Complete review').click());
    await waitFor(() => expect(complete).toHaveBeenCalledTimes(1));
    expect(field('Note for the customer')!.findControl()!.findInput()!.isDisabled()).toBe(true);
    await act(async () => finish());
    await waitFor(() => expect(exit).toHaveBeenCalled());
    unmount();
    await new Promise((r) => setTimeout(r, 20));
    expect(saveAnswers).not.toHaveBeenCalled();
  });

  it('Release saves the answers first, and gives the item back only once they are saved', async () => {
    renderScreen();
    answerYes();
    fireEvent.click(barButton('Release')!.getElement());
    const modal = await waitFor(
      () =>
        page()
          .findAllModals()
          .find((m) => m.isVisible())!,
    );
    act(() => modal.findContent().findSelect()!.openDropdown());
    act(() => modal.findContent().findSelect()!.selectOptionByValue('Out of time'));
    act(() => dialogButton('Release').click());
    await waitFor(() => expect(releaseItem).toHaveBeenCalledTimes(1));
    expect(order).toEqual(['saveReviewAnswers', 'releaseReviewItem']);
  });

  it('Release stops, saying so, when the answers could not be saved', async () => {
    saveAnswers.mockRejectedValueOnce(new Error('network down'));
    renderScreen();
    answerYes();
    fireEvent.click(barButton('Release')!.getElement());
    const modal = await waitFor(
      () =>
        page()
          .findAllModals()
          .find((m) => m.isVisible())!,
    );
    act(() => modal.findContent().findSelect()!.openDropdown());
    act(() => modal.findContent().findSelect()!.selectOptionByValue('Out of time'));
    act(() => dialogButton('Release').click());
    await waitFor(() => expect(setErrorMessage).toHaveBeenCalledWith('Failed to release the item: Your latest answers could not be saved'));
    expect(releaseItem).not.toHaveBeenCalled();
  });

  it('Send back discards the answers: nothing typed is saved', async () => {
    const { unmount } = renderScreen();
    answerYes();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() => completion()!.findContent().findRadioGroup()!.findInputByValue('send-back')!.click());
    act(() => dialogButton('Send back').click());
    await waitFor(() => expect(sendBackItem).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(exit).toHaveBeenCalled());
    unmount();
    await new Promise((r) => setTimeout(r, 20));
    expect(saveAnswers).not.toHaveBeenCalled();
  });

  it('words answers that are not valid apart from required ones left unanswered', async () => {
    server.detail = detailFor({
      questionnaire: JSON.stringify({
        ...QUESTIONNAIRE,
        questions: [...QUESTIONNAIRE.questions, { key: 'amount', label: 'Amount', type: 'number', maximum: 10 }],
      }),
      answers: JSON.stringify({ amount: 50 }),
      answersRevision: 1,
    });
    renderScreen();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() =>
      expect(errorAlerts()).toContain(
        'Answer the required questions before submitting: Approve this name change? Correct these answers before submitting: Amount',
      ),
    );
  });

  it('Send back while an autosave is pending: nothing typed is saved, even while it runs', async () => {
    // Longer than the autosave delay, so a pending save would fire while it runs.
    sendBackItem.mockImplementation(() => new Promise((r) => setTimeout(r, 2600)));
    const { unmount } = renderScreen();
    answerYes();
    fireEvent.click(barButton('Submit')!.getElement());
    await waitFor(() => expect(completion()).toBeDefined());
    act(() => completion()!.findContent().findRadioGroup()!.findInputByValue('send-back')!.click());
    act(() => dialogButton('Send back').click());
    await waitFor(() => expect(sendBackItem).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(exit).toHaveBeenCalled(), { timeout: 4000 });
    unmount();
    expect(saveAnswers).not.toHaveBeenCalled();
  }, 10000);
});
