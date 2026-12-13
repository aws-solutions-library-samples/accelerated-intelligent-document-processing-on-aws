// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The History dialog of a document (D18). What has to hold: with an `objectKey` it has
 * three tabs, Timeline, Field Edits and Review Results, each read from the document's
 * history with its own kind, the first time it opens; each shows a loading state, "No
 * history yet" when there is nothing, and an error Alert when the read fails (never an
 * empty table); Load more reads the next page, and a refused token offers to load from
 * the start; the Timeline labels every event, says what its details hold, shows the note
 * and the run or cycle, and marks a row read from the earlier review records; Field Edits
 * lists every section's changed fields from `field_edited` entries; Review Results lists
 * the results with reason, target, note, reviewer and queue; and without an `objectKey`
 * (the Test Studio label editor) the dialog is as before: Field Edits and Review Activity.
 */

import React from 'react';
import { act, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';

const listDocumentHistory = vi.fn();
vi.mock('../../document-history/history-api', () => ({
  HISTORY_PAGE_SIZE: 50,
  listDocumentHistory: (...a: unknown[]) => listDocumentHistory(...a),
}));

import EditorHistoryModal from '../EditorHistoryModal';
import { eventLabel, historyEventMessageByCode } from '../../document-history/history-event-labels';

type Entry = Record<string, unknown>;
const entry = (id: string, at: string, event: string, over: Entry = {}): Entry => ({
  id,
  at,
  event,
  actor: 'ann@example.com',
  source: 'queue',
  legacy: false,
  ...over,
});
const page = (entries: Entry[], nextToken: string | null = null) => ({ entries, nextToken });

const modal = () => createWrapper(document.body).findModal()!;
const alert = () => createWrapper(modal().getElement()).findAlert();
const content = () => modal().findContent().getElement().textContent ?? '';
const tabs = () => createWrapper(document.body).findTabs()!;
const table = () => tabs().findTabContent()!.findTable()!;
const kindsRead = () => listDocumentHistory.mock.calls.map((c) => c[0].kind);

const renderReport = () => render(<EditorHistoryModal visible onDismiss={() => undefined} objectKey="in/a.pdf" />);

beforeEach(() => {
  listDocumentHistory.mockReset();
});

describe('the document History dialog', () => {
  it('offers Timeline, Field Edits and Review Results, reading each kind the first time its tab opens', async () => {
    listDocumentHistory.mockResolvedValue(page([]));
    renderReport();
    expect(modal().findHeader().getElement().textContent).toBe('History');
    expect(
      tabs()
        .findTabLinks()
        .map((t) => t.getElement().textContent),
    ).toEqual(['Timeline', 'Field Edits', 'Review Results']);
    await waitFor(() => expect(kindsRead()).toEqual(['ALL']));
    expect(listDocumentHistory.mock.calls[0][0]).toMatchObject({ objectKey: 'in/a.pdf', nextToken: null });
    act(() => tabs().findTabLinkByIndex(2)!.click());
    await waitFor(() => expect(kindsRead()).toEqual(['ALL', 'FIELD_EDITS']));
    act(() => tabs().findTabLinkByIndex(3)!.click());
    await waitFor(() => expect(kindsRead()).toEqual(['ALL', 'FIELD_EDITS', 'REVIEW_RESULTS']));
    // Back to a tab already read: it is not read again.
    act(() => tabs().findTabLinkByIndex(1)!.click());
    expect(kindsRead()).toHaveLength(3);
  });

  it('shows a loading state, then "No history yet"', async () => {
    let answer: (value: unknown) => void = () => undefined;
    listDocumentHistory.mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    renderReport();
    expect(content()).toContain('Loading the history');
    await act(async () => answer(page([])));
    await waitFor(() => expect(table().findEmptySlot()!.getElement().textContent).toContain('No history yet'));
    expect(alert()).toBeNull();
  });

  it('shows an error Alert, not an empty history, when the read fails', async () => {
    listDocumentHistory.mockRejectedValue({ errors: [{ message: 'Internal error', errorType: 'InternalFailure' }] });
    renderReport();
    await waitFor(() => expect(alert()).not.toBeNull());
    expect(alert()!.getElement().textContent).toContain("load the document's history");
    expect(content()).not.toContain('No history yet');
  });

  it('labels each event and shows its details, note, run or cycle, and a row from the earlier records', async () => {
    listDocumentHistory.mockResolvedValue(
      page([
        entry('h3', '2026-10-22T09:00:00Z', 'released', {
          cycleId: 'cycle-7',
          details: JSON.stringify({ reason: 'Wrong queue', note: 'Belongs to claims', review: { review_result: 'released' } }),
        }),
        entry('h2', '2026-10-21T09:00:00Z', 'run_finished', {
          actor: null,
          source: 'run',
          runId: 'arn:aws:states:us-east-1:000000000000:execution:sm:run-42',
          details: JSON.stringify({ status: 'COMPLETED' }),
        }),
        entry('h1', '2026-10-20T09:00:00Z', 'skip_all', { source: 'legacy', legacy: true, actor: 'rev@example.com' }),
      ]),
    );
    renderReport();
    await waitFor(() => expect(table().findRows()).toHaveLength(3));
    const rows = table()
      .findRows()
      .map((r) => r.getElement().textContent ?? '');
    expect(rows[0]).toContain('Released');
    expect(rows[0]).toContain('Wrong queue');
    expect(rows[0]).toContain('Belongs to claims');
    expect(rows[0]).toContain('cycle-7');
    expect(rows[1]).toContain('Processing run finished');
    expect(rows[1]).toContain('run-42');
    expect(rows[2]).toContain('Review skipped (Skip All Reviews)');
    expect(rows[2]).toContain('From the earlier review records');
    expect(rows[2]).toContain('rev@example.com');
    // The note is cut to one line, with the whole note on hover.
    expect(table().find('span[title="Belongs to claims"]')).not.toBeNull();
  });

  it('reads the next page with Load more, and offers to start again when its token is refused', async () => {
    listDocumentHistory
      .mockResolvedValueOnce(page([entry('h2', '2026-10-21T09:00:00Z', 'claimed')], 't1'))
      .mockResolvedValueOnce(page([entry('h1', '2026-10-20T09:00:00Z', 'routed')], 't2'))
      .mockRejectedValueOnce({ errors: [{ message: 'BAD_CURSOR: the page token is not valid', errorType: 'BadRequest' }] });
    renderReport();
    await waitFor(() => expect(table().findRows()).toHaveLength(1));
    const loadMore = () =>
      table()
        .findFooterSlot()!
        .findAllButtons()
        .find((b) => b.getElement().textContent === 'Load more')!;
    act(() => loadMore().click());
    await waitFor(() => expect(table().findRows()).toHaveLength(2));
    expect(listDocumentHistory.mock.calls[1][0]).toMatchObject({ kind: 'ALL', nextToken: 't1' });
    act(() => loadMore().click());
    await waitFor(() => expect(table().findFooterSlot()!.getElement().textContent).toContain('Load from the start'));
    expect(table().findRows()).toHaveLength(2);
  });

  it('lists every section’s field edits from the history', async () => {
    listDocumentHistory.mockResolvedValue(
      page([
        entry('h2', '2026-10-21T09:00:00Z', 'field_edited', {
          source: 'edit',
          details: JSON.stringify({ section_id: '2', changes: [{ field: 'Total', from: 10, to: 12 }], change_count: 1 }),
        }),
        entry('h1', '2026-10-20T09:00:00Z', 'field_edited', {
          source: 'edit',
          actor: 'bob@example.com',
          details: JSON.stringify({
            section_id: '1',
            changes: [
              { field: 'Name', from: 'Ann', to: 'Bob' },
              { field: 'Address.City', from: null, to: 'Paris' },
            ],
            change_count: 2,
          }),
        }),
      ]),
    );
    renderReport();
    act(() => tabs().findTabLinkByIndex(2)!.click());
    await waitFor(() => expect(table().findRows()).toHaveLength(3));
    expect(
      table()
        .findColumnHeaders()
        .map((h) => h.getElement().textContent),
    ).toEqual(['When', 'Section', 'Field', 'From', 'To', 'By']);
    const rows = table()
      .findRows()
      .map((r) => r.getElement().textContent ?? '');
    expect(rows[0]).toMatch(/2.*Total.*10.*12.*ann@example\.com/);
    expect(rows[1]).toMatch(/1.*Name.*Ann.*Bob.*bob@example\.com/);
    expect(rows[2]).toMatch(/Address\.City.*\(empty\).*Paris/);
  });

  it('lists a key a save changed outside the extracted values, with no values', async () => {
    listDocumentHistory.mockResolvedValue(
      page([
        entry('h1', '2026-10-20T09:00:00Z', 'field_edited', {
          source: 'edit',
          details: JSON.stringify({
            section_id: '1',
            changes: [{ field: 'Total', from: 10, to: 12 }],
            change_count: 1,
            other_changed_keys: ['document_class'],
          }),
        }),
      ]),
    );
    renderReport();
    act(() => tabs().findTabLinkByIndex(2)!.click());
    await waitFor(() => expect(table().findRows()).toHaveLength(2));
    const rows = table()
      .findRows()
      .map((r) => r.getElement().textContent ?? '');
    expect(rows[0]).toMatch(/1.*Total.*10.*12/);
    expect(rows[1]).toMatch(/1.*document_class.*-.*-.*ann@example\.com/);
  });

  it('lists the review results, the latest and the earlier ones, with their notes', async () => {
    const review = (result: string, note: string, at: string) => ({
      review_result: result,
      review_reason: 'needs_legal',
      review_reason_label: 'Needs legal review',
      review_target: 'legal',
      review_note: note,
      reviewed_by: 'ann@example.com',
      reviewed_at: at,
      review_queue: 'claims',
    });
    listDocumentHistory.mockResolvedValue(
      page([
        entry('h2', '2026-10-21T09:00:00Z', 'completed', {
          details: JSON.stringify({ review: review('rerouted', 'Second look', '2026-10-21T09:00:00Z') }),
        }),
        entry('h1', '2026-10-20T09:00:00Z', 'completed', {
          details: JSON.stringify({ review: review('accepted', 'First look', '2026-10-20T09:00:00Z') }),
        }),
        // A result event with no recorded result lists nothing.
        entry('h0', '2026-10-19T09:00:00Z', 'completed'),
      ]),
    );
    renderReport();
    act(() => tabs().findTabLinkByIndex(3)!.click());
    await waitFor(() => expect(table().findRows()).toHaveLength(2));
    const rows = table()
      .findRows()
      .map((r) => r.getElement().textContent ?? '');
    expect(rows[0]).toContain('Second look');
    expect(rows[0]).toContain('Needs legal review → legal');
    expect(rows[0]).toContain('claims');
    expect(rows[1]).toContain('First look');
  });

  it('shows "No history yet" on Review Results when no review has ended', async () => {
    listDocumentHistory.mockResolvedValue(page([]));
    renderReport();
    act(() => tabs().findTabLinkByIndex(3)!.click());
    await waitFor(() => expect(table().findEmptySlot()!.getElement().textContent).toContain('No history yet'));
  });

  it('without a document (the Test Studio label editor) is as before: Field Edits and Review Activity', () => {
    render(<EditorHistoryModal visible onDismiss={() => undefined} sectionData={{ inference_result: {} }} reviewHistory={[]} />);
    expect(
      tabs()
        .findTabLinks()
        .map((t) => t.getElement().textContent),
    ).toEqual(['Field Edits', 'Review Activity']);
    expect(listDocumentHistory).not.toHaveBeenCalled();
  });
});

describe('the history event labels', () => {
  it('label every code with its English text, and an unknown one readably', () => {
    for (const [code, message] of Object.entries(historyEventMessageByCode)) expect(eventLabel(code)).toBe(message.defaultMessage);
    expect(eventLabel('lease_expired')).toBe('Claim expired');
    expect(eventLabel('assigned')).toBe('Assigned');
    expect(Object.keys(historyEventMessageByCode)).not.toContain('assigned');
    expect(eventLabel('something_new')).toBe('Something new');
  });
});
