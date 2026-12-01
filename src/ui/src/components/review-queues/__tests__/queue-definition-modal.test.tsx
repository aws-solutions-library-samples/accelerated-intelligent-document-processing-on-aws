// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The queue dialog in Review Studio › Review Management. What has to hold: creating reads
 * "Create Queue"; the fields in the two columns each carry a one-line description so
 * the inputs line up; a production queue has no confidence threshold, and its Enabled
 * switch is prefilled and sent on save; and a Test Studio queue, which has no switch,
 * saves without it. Every reason list is edited with the shared ReasonListEditor: a
 * production queue's accepted, reroute, reject and release reasons, all four sent on
 * save; a Test Studio queue's release reasons only. A new queue's empty reject and
 * release lists are left out so it gets the backend's defaults; an existing queue keeps
 * at least one of each.
 */

import React from 'react';
import { act, fireEvent, render, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import type { FormFieldWrapper } from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const createReviewQueue = vi.fn();
const updateReviewQueue = vi.fn();
const updateTestSetQueue = vi.fn();
const listReviewQueues = vi.fn();
vi.mock('../reviewer-assignment', () => ({
  createReviewQueue: (...a: unknown[]) => createReviewQueue(...a),
  listReviewQueues: (...a: unknown[]) => listReviewQueues(...a),
  updateReviewQueue: (...a: unknown[]) => updateReviewQueue(...a),
  updateTestSetQueue: (...a: unknown[]) => updateTestSetQueue(...a),
}));

import QueueDefinitionModal from '../QueueDefinitionModal';
import type { ReviewQueueDefinition } from '../../../graphql/generated/operation-types';

const queue = (over: Partial<ReviewQueueDefinition> = {}): ReviewQueueDefinition => ({
  id: 'claims',
  name: 'Claims',
  description: '',
  priority: 1,
  checklist: [],
  rejectReasons: ['Wrong document type'],
  releaseReasons: ['Out of time'],
  acceptedReasons: [],
  reroutedReasons: [],
  timeLimitMinutes: 60,
  eligibleAnnotators: [],
  isDefaultQueue: false,
  enabled: false,
  ...over,
});

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const open = (props: Partial<React.ComponentProps<typeof QueueDefinitionModal>> = {}) => {
  const onSaved = vi.fn();
  render(
    <QueueDefinitionModal
      visible
      queue={null}
      existingIds={[]}
      annotators={[]}
      annotatorsLoading={false}
      onDismiss={() => undefined}
      onSaved={onSaved}
      {...props}
    />,
    { wrapper: English },
  );
  return onSaved;
};

const modal = () => {
  const m = createWrapper(document.body).findModal();
  if (!m) throw new Error('modal not rendered');
  return m;
};

const field = (label: string): FormFieldWrapper => {
  const match = createWrapper(document.body)
    .findAllFormFields()
    .find((w) => w.findLabel()?.getElement().textContent === label);
  if (!match) throw new Error(`no field ${label}`);
  return match;
};

const setInput = (label: string, value: string) => field(label).findControl()!.findInput()!.setInputValue(value);
const placeholder = (label: string) => field(label).findControl()!.findInput()!.findNativeInput().getElement().placeholder;
/** The footer's last button: Create or Save. */
const primary = () => modal().findFooter()!.findAllButtons().at(-1)!;
const clickSave = () => fireEvent.click(primary().getElement());

beforeEach(() => {
  document.body.innerHTML = '';
  createReviewQueue.mockReset().mockImplementation(async (input: unknown) => input);
  updateReviewQueue.mockReset().mockImplementation(async (input: unknown) => input);
  updateTestSetQueue.mockReset().mockResolvedValue({});
  listReviewQueues.mockReset().mockResolvedValue([]);
});

/** What the REST client throws for the API's refusal of a save over a newer version. */
const queueChanged = {
  errors: [
    {
      message: "QUEUE_CHANGED: queue 'claims' was changed by someone else after you opened it; reload it and make your change again",
      errorType: 'BadRequest',
    },
  ],
};

const alerts = () => createWrapper(document.body).findAllAlerts();
const changedAlert = () => alerts().find((a) => /changed by someone else/.test(a.getElement().textContent ?? ''));

describe("a save over someone else's change (#1727)", () => {
  it('sends the version the form was filled from, with the stored fields', async () => {
    const onSaved = open({ queue: queue({ version: 4, description: 'Note', eligibleAnnotators: ['a@example.com'] }) });
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateReviewQueue.mock.calls[0][0]).toMatchObject({
      id: 'claims',
      version: 4,
      description: 'Note',
      eligibleAnnotators: ['a@example.com'],
    });
  });

  it('sends no version when creating', async () => {
    const onCreated = open();
    setInput('Queue id', 'new-q');
    setInput('Name', 'New');
    clickSave();
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect((createReviewQueue.mock.calls[0][0] as Record<string, unknown>).version).toBeUndefined();
  });

  it('sends no version when the API reported none (an older backend)', async () => {
    const onSaved = open({ queue: queue() });
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect((updateReviewQueue.mock.calls[0][0] as Record<string, unknown>).version).toBeUndefined();
  });

  it('says the queue changed, keeps the dialog open and offers a reload', async () => {
    updateReviewQueue.mockRejectedValueOnce(queueChanged);
    const onSaved = open({ queue: queue({ version: 1 }) });
    clickSave();
    await waitFor(() => expect(changedAlert()).toBeTruthy());
    expect(onSaved).not.toHaveBeenCalled();
    const text = changedAlert()!.getElement().textContent ?? '';
    expect(text).toMatch(/your changes were not saved/i);
    expect(text).not.toMatch(/QUEUE_CHANGED/);
    expect(changedAlert()!.findActionSlot()!.findButton()!.getElement().textContent).toBe('Reload queue');
    // The generic failure banner is not shown as well.
    expect(modal().findContent().getElement().textContent).not.toMatch(/Failed to save the queue/);
  });

  it('reloads the stored queue into the form, and the next save sends its version', async () => {
    updateReviewQueue.mockRejectedValueOnce(queueChanged);
    listReviewQueues.mockResolvedValue([
      queue({ id: 'other', version: 9 }),
      queue({
        name: 'Claims (renamed)',
        priority: 7,
        description: 'Their note',
        eligibleAnnotators: ['b@example.com'],
        releaseReasons: ['Busy'],
        timeLimitMinutes: 15,
        enabled: true,
        version: 2,
      }),
    ]);
    const onSaved = open({ queue: queue({ version: 1 }) });
    setInput('Priority', '3');
    clickSave();
    await waitFor(() => expect(changedAlert()).toBeTruthy());
    fireEvent.click(changedAlert()!.findActionSlot()!.findButton()!.getElement());
    await waitFor(() => expect(changedAlert()).toBeFalsy());
    expect(field('Name').findControl()!.findInput()!.getInputValue()).toBe('Claims (renamed)');
    expect(field('Priority').findControl()!.findInput()!.getInputValue()).toBe('7');
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    // Every field comes from the reloaded definition, so the save keeps the other Admin's change.
    expect(updateReviewQueue.mock.calls[1][0]).toEqual(
      expect.objectContaining({
        id: 'claims',
        name: 'Claims (renamed)',
        description: 'Their note',
        priority: 7,
        timeLimitMinutes: 15,
        eligibleAnnotators: ['b@example.com'],
        releaseReasons: ['Busy'],
        enabled: true,
        version: 2,
      }),
    );
  });

  it("keeps what was typed, and the warning, when the page's poll hands it a newer copy", async () => {
    // ReviewQueuePage passes the definition from its polled list, a new object every poll.
    updateReviewQueue.mockRejectedValueOnce(queueChanged);
    const props = {
      visible: true,
      existingIds: [],
      annotators: [],
      annotatorsLoading: false,
      onDismiss: () => undefined,
      onSaved: vi.fn(),
    };
    const { rerender } = render(<QueueDefinitionModal {...props} queue={queue({ version: 1 })} />, { wrapper: English });
    setInput('Priority', '3');
    clickSave();
    await waitFor(() => expect(changedAlert()).toBeTruthy());
    act(() => rerender(<QueueDefinitionModal {...props} queue={queue({ version: 2, name: 'Polled' })} />));
    expect(changedAlert()).toBeTruthy();
    expect(field('Priority').findControl()!.findInput()!.getInputValue()).toBe('3');
    // Pointed at another queue, the dialog does refill.
    act(() => rerender(<QueueDefinitionModal {...props} queue={queue({ id: 'other', name: 'Other', version: 5 })} />));
    expect(changedAlert()).toBeFalsy();
    expect(field('Name').findControl()!.findInput()!.getInputValue()).toBe('Other');
  });

  it('says so when the queue was deleted in the meantime', async () => {
    updateReviewQueue.mockRejectedValueOnce(queueChanged);
    listReviewQueues.mockResolvedValue([]);
    open({ queue: queue({ version: 1 }) });
    clickSave();
    await waitFor(() => expect(changedAlert()).toBeTruthy());
    fireEvent.click(changedAlert()!.findActionSlot()!.findButton()!.getElement());
    await waitFor(() => expect(changedAlert()!.getElement().textContent).toMatch(/no longer exists/));
  });

  it('shows any other failure as before', async () => {
    updateReviewQueue.mockRejectedValueOnce({ errors: [{ message: 'BAD_ARGUMENT: priority', errorType: 'BadRequest' }] });
    open({ queue: queue({ version: 1 }) });
    clickSave();
    await waitFor(() => expect(modal().findContent().getElement().textContent).toMatch(/Failed to save the queue: BAD_ARGUMENT/));
    expect(changedAlert()).toBeFalsy();
  });
});

describe('the queue dialog', () => {
  it('is titled "Create Queue" when creating, with a Create button', () => {
    open();
    expect(modal().findHeader().getElement().textContent).toBe('Create Queue');
    expect(primary().getElement().textContent).toBe('Create');
  });

  it('keeps the settings title when editing', () => {
    open({ queue: queue() });
    expect(modal().findHeader().getElement().textContent).toBe('Queue Settings: Claims');
  });

  it('pairs Queue id/Name and Priority/Time limit, then Enabled, each with a one-line description', () => {
    open();
    const all = createWrapper(document.body).findAllFormFields();
    const fields = all.slice(0, 5);
    // The five share one two-column layout, which the full-width fields below are outside.
    const first = fields[0].getElement();
    let layout: HTMLElement | null = first.parentElement;
    while (layout && !layout.contains(fields[4].getElement())) layout = layout.parentElement;
    expect(layout?.contains(field('Description').getElement())).toBe(false);
    expect(fields.map((f) => f.findLabel()?.getElement().textContent)).toEqual([
      'Queue id',
      'Name',
      'Priority',
      'Time limit (minutes)',
      'Enabled',
    ]);
    for (const f of fields) {
      const description = f.findDescription()?.getElement().textContent ?? '';
      expect(description, `${f.findLabel()?.getElement().textContent} description`).not.toBe('');
      expect(description.length, `${f.findLabel()?.getElement().textContent} description stays one line`).toBeLessThanOrEqual(50);
    }
    expect(field('Queue id').findDescription()!.getElement().textContent).not.toMatch(/hitl\.review_queues/);
  });

  it('shows an example name and an example id', () => {
    open();
    expect(placeholder('Name')).toBe('e.g. High-value claims');
    expect(placeholder('Queue id')).toBe('e.g. claims-high-value');
  });

  it('words the example name in the UI language and keeps the example id as it is', () => {
    render(
      <IntlProvider
        locale="fr-CA"
        defaultLocale="en"
        messages={{
          'reviewQueues.queueSettings.example': 'p. ex. {example}',
          'reviewQueues.queueSettings.nameExample': 'Réclamations de grande valeur',
        }}
      >
        <QueueDefinitionModal
          visible
          queue={null}
          existingIds={[]}
          annotators={[]}
          annotatorsLoading={false}
          onDismiss={() => undefined}
          onSaved={vi.fn()}
        />
      </IntlProvider>,
    );
    expect(placeholder('Name')).toBe('p. ex. Réclamations de grande valeur');
    expect(placeholder('Queue id')).toBe('p. ex. claims-high-value');
  });

  it('has no confidence threshold field', () => {
    open({ queue: queue() });
    const labels = createWrapper(document.body)
      .findAllFormFields()
      .map((f) => f.findLabel()?.getElement().textContent);
    expect(labels).not.toContain('Confidence threshold');
  });

  it('describes the Default queue as what the built-in rules and a missing or disabled queue send documents to', () => {
    open({ queue: queue({ id: 'default', name: 'Default', isDefaultQueue: true }) });
    const text = modal().findContent().getElement().textContent ?? '';
    expect(text).toContain(
      'The built-in routing rules send documents here, and so does a routing rule whose own queue is missing or disabled. Documents are held for review only while this queue is enabled.',
    );
    expect(text).not.toContain('HITL');
    expect(field('Enabled').findConstraint()!.getElement().textContent).toBe(
      'While the Default queue is off, no document is held for review.',
    );
  });

  it('says of another queue that routing rules name it by its id, and where its documents go while it is off', () => {
    open({ queue: queue() });
    expect(alerts()).toHaveLength(0);
    expect(field('Queue id').findConstraint()!.getElement().textContent).toBe('Routing rules name the queue by this id.');
    expect(field('Enabled').findConstraint()!.getElement().textContent).toBe(
      'Documents a routing rule sends to a disabled queue go to the Default queue instead.',
    );
  });

  it('does not say that priority waits for a second queue', () => {
    open({ queue: queue() });
    expect(field('Priority').findConstraint()!.getElement().textContent).toBe(
      'A whole number. For information: orders the queues and Next item.',
    );
  });

  it('sends the Enabled switch on create, defaulting to on, and no threshold', async () => {
    const onSaved = open();
    setInput('Queue id', 'claims');
    setInput('Name', 'Claims');
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(createReviewQueue).toHaveBeenCalledWith(expect.objectContaining({ id: 'claims', enabled: true }));
    expect(createReviewQueue.mock.calls[0][0]).not.toHaveProperty('confidenceThreshold');
  });

  it('prefills the stored switch on edit and sends the edited value', async () => {
    const onSaved = open({ queue: queue() });
    const toggle = field('Enabled').findControl()!.findToggle()!;
    expect(toggle.findNativeInput().getElement().checked).toBe(false);
    fireEvent.click(toggle.findNativeInput().getElement());
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateReviewQueue).toHaveBeenCalledWith(expect.objectContaining({ id: 'claims', enabled: true }));
    expect(updateReviewQueue.mock.calls[0][0]).not.toHaveProperty('confidenceThreshold');
  });

  it('leaves the switch off a Test Studio queue, which has none', async () => {
    const onSaved = open({
      testSet: { testSetId: 'ts-1', name: 'Invoices', priority: 0, claimLeaseMinutes: 30, releaseReasons: ['Out of time'] },
    });
    const labels = createWrapper(document.body)
      .findAllFormFields()
      .map((f) => f.findLabel()?.getElement().textContent);
    expect(labels).not.toContain('Confidence threshold');
    expect(labels).not.toContain('Enabled');
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const sent = updateTestSetQueue.mock.calls[0][0] as Record<string, unknown>;
    expect(sent).not.toHaveProperty('confidenceThreshold');
    expect(sent).not.toHaveProperty('enabled');
    // A Test Studio queue has release reasons only, saved with its settings.
    expect(sent.releaseReasons).toEqual(['Out of time']);
    expect(sent).not.toHaveProperty('skipReasons');
    expect(labels).toEqual(expect.arrayContaining(['Release reasons']));
    expect(labels).not.toContain('Reject reasons');
    expect(labels).not.toContain('Accepted reasons');
    expect(labels).not.toContain('Reroute reasons');
  });

  /** The editor under a list's label. */
  const editor = (label: string) => field(label).findControl()!.findAttributeEditor()!;
  const rowInput = (label: string, row: number, column: number) =>
    editor(label).findRow(row)!.findField(column)!.findControl()!.findInput()!;

  it('edits the reject reasons, which an edit sends back with the other lists', async () => {
    const onSaved = open({ queue: queue({ rejectReasons: ['Illegible', 'Wrong document'] }) });
    expect(rowInput('Reject reasons', 1, 1).getInputValue()).toBe('Illegible');
    rowInput('Reject reasons', 2, 1).setInputValue('Wrong document type');
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateReviewQueue).toHaveBeenCalledWith(
      expect.objectContaining({
        rejectReasons: ['Illegible', 'Wrong document type'],
        releaseReasons: ['Out of time'],
        acceptedReasons: [],
        reroutedReasons: [],
      }),
    );
  });

  it('sends all four lists: accepted and reroute reasons with their keys, a reroute with its target', async () => {
    const onSaved = open({
      queue: queue({
        acceptedReasons: [{ key: 'verified', label: 'Verified against source', target: null }],
        reroutedReasons: [{ key: 'fraud_team', label: 'Reroute to Fraud team', target: 'Fraud team' }],
      }),
    });
    // A saved key cannot be changed: routing rules name it.
    expect(rowInput('Accepted reasons', 1, 2).findNativeInput().getElement().disabled).toBe(true);
    fireEvent.click(editor('Reroute reasons').findAddButton().getElement());
    rowInput('Reroute reasons', 2, 1).setInputValue('Needs a second look');
    editor('Reroute reasons').findRow(2)!.findField(3)!.findControl()!.findAutosuggest()!.setInputValue('second_look');
    clickSave();
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(updateReviewQueue).toHaveBeenCalledWith(
      expect.objectContaining({
        acceptedReasons: [{ key: 'verified', label: 'Verified against source' }],
        reroutedReasons: [
          { key: 'fraud_team', label: 'Reroute to Fraud team', target: 'Fraud team' },
          { key: 'needs_a_second_look', label: 'Needs a second look', target: 'second_look' },
        ],
      }),
    );
  });

  it('refuses a reroute reason with no target', async () => {
    open({ queue: queue() });
    fireEvent.click(editor('Reroute reasons').findAddButton().getElement());
    rowInput('Reroute reasons', 1, 1).setInputValue('Fraud team');
    clickSave();
    await waitFor(() => expect(modal().findContent().getElement().textContent).toContain('Enter where this reason sends the document.'));
    expect(updateReviewQueue).not.toHaveBeenCalled();
  });

  it('refuses to save an existing queue with no release reasons', async () => {
    open({ queue: queue() });
    fireEvent.click(editor('Release reasons').findRow(1)!.findRemoveButton()!.getElement());
    clickSave();
    await waitFor(() => expect(modal().findContent().getElement().textContent).toContain('Enter at least one reason.'));
    expect(updateReviewQueue).not.toHaveBeenCalled();
  });

  it('sends no release reasons for a new queue left empty, so it gets the defaults', async () => {
    const onCreated = open();
    setInput('Queue id', 'claims');
    setInput('Name', 'Claims');
    clickSave();
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect((createReviewQueue.mock.calls[0][0] as Record<string, unknown>).releaseReasons).toBeUndefined();
    expect((createReviewQueue.mock.calls[0][0] as Record<string, unknown>).acceptedReasons).toEqual([]);
  });

  it('sends no reject reasons for a new queue, so it gets the defaults', async () => {
    const onCreated = open();
    setInput('Queue id', 'claims');
    setInput('Name', 'Claims');
    clickSave();
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect((createReviewQueue.mock.calls[0][0] as Record<string, unknown>).rejectReasons).toBeUndefined();
  });
});
