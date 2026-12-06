// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Questionnaire tab of a production queue's settings. What has to hold: the saved
 * questionnaire round-trips into the API input exactly, with an added question and the
 * two content settings; a questionnaire left as it was is not sent, so opening the
 * dialog never makes a new version or turns a checklist into questions; a saved
 * question's key and type can't be edited, and a new question's key is generated from
 * its label; a queue with a checklist and no questionnaire shows its items as check_1,
 * check_2, ...; Save is held while a question is open in the editor; and the service's
 * BAD_QUESTIONNAIRE refusal is shown in the form, with its reason.
 */

import React from 'react';
import { act, cleanup, render, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import type { FormFieldWrapper } from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const createReviewQueue = vi.fn();
const updateReviewQueue = vi.fn();
vi.mock('../reviewer-assignment', () => ({
  createReviewQueue: (...a: unknown[]) => createReviewQueue(...a),
  listReviewQueues: vi.fn().mockResolvedValue([]),
  updateReviewQueue: (...a: unknown[]) => updateReviewQueue(...a),
  updateTestSetQueue: vi.fn(),
}));

import QueueDefinitionModal from '../QueueDefinitionModal';
import type { ReviewQueueDefinition } from '../../../graphql/generated/operation-types';

const SAVED_QUESTIONS = [
  { key: 'approve_change', label: 'Approve this name change?', type: 'yes_no', required: true, help: '' },
  {
    key: 'decline_reason',
    label: 'Why not?',
    type: 'choice',
    required: true,
    help: '',
    choices: [
      { key: 'name_mismatch', label: "Name doesn't match the account" },
      { key: 'other', label: 'Other' },
    ],
    show_when: { question: 'approve_change', operator: 'is', values: [false] },
  },
];

const queue = (over: Partial<ReviewQueueDefinition> = {}): ReviewQueueDefinition => ({
  id: 'customer-changes',
  name: 'Customer changes',
  description: '',
  priority: 1,
  checklist: [],
  rejectReasons: ['Illegible'],
  releaseReasons: ['Out of time'],
  acceptedReasons: [],
  reroutedReasons: [],
  timeLimitMinutes: 60,
  eligibleAnnotators: [],
  isDefaultQueue: false,
  enabled: true,
  version: 7,
  questionnaire: JSON.stringify({ id: 'customer-changes', version: 3, questions: SAVED_QUESTIONS }),
  extractedData: 'edit',
  documentPages: 'shown',
  ...over,
});

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const open = (q: ReviewQueueDefinition) => {
  const onSaved = vi.fn();
  render(
    <QueueDefinitionModal
      visible
      queue={q}
      existingIds={[]}
      annotators={[]}
      annotatorsLoading={false}
      onDismiss={() => undefined}
      onSaved={onSaved}
    />,
    { wrapper: English },
  );
  return onSaved;
};

const page = () => createWrapper(document.body);
const modal = () => page().findModal()!;
const showTab = (id: string) => act(() => page().findTabs()!.findTabLinkById(id)!.click());
const field = (label: string): FormFieldWrapper => {
  const match = page()
    .findAllFormFields()
    .find((w) => w.findLabel()?.getElement().textContent === label);
  if (!match) throw new Error(`no field ${label}`);
  return match;
};
const buttonNamed = (text: string) => {
  const b = page()
    .findAllButtons()
    .find((w) => w.getElement().textContent === text);
  if (!b) throw new Error(`no ${text} button`);
  return b;
};
const save = () => act(() => modal().findFooter()!.findAllButtons().at(-1)!.click());
/** Each question row's key cell. */
const keys = () => {
  const table = page().findTable()!;
  return table.findRows().map((_, i) => table.findBodyCell(i + 1, 2)!.getElement().textContent);
};
const sentQuestionnaire = () => {
  const raw = (updateReviewQueue.mock.calls[0][0] as Record<string, unknown>).questionnaire;
  return raw === undefined ? undefined : JSON.parse(raw as string);
};

beforeEach(() => {
  document.body.innerHTML = '';
  createReviewQueue.mockReset().mockImplementation(async (input: unknown) => input);
  updateReviewQueue.mockReset().mockImplementation(async (input: unknown) => input);
});

describe('the Questionnaire tab', () => {
  it('round-trips the saved questions into the input, with an added question and the content settings', async () => {
    const onSaved = open(queue());
    showTab('questionnaire');
    expect(modal().findContent().getElement().textContent).toContain('Version 3');
    expect(keys()).toEqual(['approve_change', 'decline_reason']);

    act(() => buttonNamed('Add question').click());
    field('Question').findControl()!.findInput()!.setInputValue('Evidence checked?');
    // The key is generated from the label.
    expect(field('Key').findControl()!.findInput()!.getInputValue()).toBe('evidence_checked');
    act(() => page().findContainer()!.findFooter()!.findAllButtons().at(-1)!.click());
    expect(keys()).toEqual(['approve_change', 'decline_reason', 'evidence_checked']);

    act(() => field('Extracted data').findControl()!.findTiles()!.findInputByValue('view_only')!.click());
    act(() => field('Document pages').findControl()!.findTiles()!.findInputByValue('not_shown')!.click());
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const input = updateReviewQueue.mock.calls[0][0] as Record<string, unknown>;
    expect(input).toMatchObject({ extractedData: 'view_only', documentPages: 'not_shown', checklist: [], version: 7 });
    expect(sentQuestionnaire()).toEqual({
      questions: [...SAVED_QUESTIONS, { key: 'evidence_checked', label: 'Evidence checked?', type: 'yes_no', required: false, help: '' }],
    });
  });

  it('does not send a questionnaire left as it was', async () => {
    const onSaved = open(queue());
    showTab('questionnaire');
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(sentQuestionnaire()).toBeUndefined();
    // None of the questionnaire settings is sent: an API from before questionnaires refuses
    // an argument it does not know, and an update keeps what is stored when they are left out.
    const sent = JSON.parse(JSON.stringify(updateReviewQueue.mock.calls[0][0]));
    expect(Object.keys(sent).filter((k) => ['questionnaire', 'extractedData', 'documentPages'].includes(k))).toEqual([]);
  });

  it('sends one content setting once it is changed, and not the other', async () => {
    const onSaved = open(queue({ extractedData: 'view_only' }));
    showTab('questionnaire');
    act(() => field('Document pages').findControl()!.findTiles()!.findInputByValue('not_shown')!.click());
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const sent = updateReviewQueue.mock.calls[0][0] as Record<string, unknown>;
    expect(sent.documentPages).toBe('not_shown');
    expect(sent).not.toHaveProperty('extractedData');
  });

  it('sends the checklist empty once the queue has a questionnaire', async () => {
    const onSaved = open(queue({ checklist: ['Left over'] }));
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateReviewQueue.mock.calls[0][0]).toMatchObject({ checklist: [] });
  });

  it("can't change a saved question's key or type", () => {
    open(queue());
    showTab('questionnaire');
    const editFirst = page()
      .findAllButtons()
      .find((b) => b.getElement().getAttribute('aria-label') === 'Edit Approve this name change?')!;
    act(() => editFirst.click());
    expect(field('Key').findControl()!.findInput()!.isDisabled()).toBe(true);
    expect(field('Key').findConstraint()!.getElement().textContent).toBe('This question is saved, so its key is fixed.');
    expect(field('Type').findControl()!.findSelect()!.isDisabled()).toBe(true);
    // Its label still can be.
    field('Question').findControl()!.findInput()!.setInputValue('Approve the change?');
    expect(field('Key').findControl()!.findInput()!.getInputValue()).toBe('approve_change');
  });

  it("shows a checklist queue's items as check_1, check_2, and sends them only once the questionnaire is changed", async () => {
    const q = queue({ questionnaire: null, checklist: ['Signature present', 'Dates match'] });
    let onSaved = open(q);
    showTab('questionnaire');
    expect(keys()).toEqual(['check_1', 'check_2']);
    expect(modal().findContent().getElement().textContent).toContain('Not saved yet');
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    // Opened and saved unchanged: the checklist stays a checklist.
    expect(sentQuestionnaire()).toBeUndefined();
    expect(updateReviewQueue.mock.calls[0][0]).toMatchObject({ checklist: ['Signature present', 'Dates match'] });

    cleanup();
    updateReviewQueue.mockClear();
    onSaved = open(q);
    showTab('questionnaire');
    act(() => buttonNamed('Add question').click());
    field('Question').findControl()!.findInput()!.setInputValue('Approve?');
    act(() => page().findContainer()!.findFooter()!.findAllButtons().at(-1)!.click());
    save();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(sentQuestionnaire().questions.map((x: { key: string }) => x.key)).toEqual(['check_1', 'check_2', 'approve']);
  });

  it('holds Save while a question is open in the editor', async () => {
    open(queue());
    showTab('questionnaire');
    act(() => buttonNamed('Add question').click());
    showTab('general');
    save();
    await waitFor(() =>
      expect(modal().findContent().getElement().textContent).toContain('Add or cancel the question you are editing first'),
    );
    expect(updateReviewQueue).not.toHaveBeenCalled();
    expect(page().findTabs()!.findActiveTab()!.getElement().textContent).toBe('Questionnaire');
  });

  it("shows the service's BAD_QUESTIONNAIRE refusal with its reason", async () => {
    updateReviewQueue.mockRejectedValueOnce({
      errors: [{ message: 'BAD_QUESTIONNAIRE: a saved key keeps its meaning; use a new key instead: approve_change was a text question' }],
    });
    open(queue());
    showTab('questionnaire');
    act(() => buttonNamed('Add question').click());
    field('Question').findControl()!.findInput()!.setInputValue('Anything');
    act(() => page().findContainer()!.findFooter()!.findAllButtons().at(-1)!.click());
    save();
    await waitFor(() =>
      expect(modal().findContent().getElement().textContent).toContain(
        'The questionnaire was not saved: a saved key keeps its meaning; use a new key instead: approve_change was a text question',
      ),
    );
  });
});
