// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * History › Field Edits of the open section (the Test Studio label editor). What has to
 * hold: it is a table like Review Activity (When, By, then the change), with an empty
 * table rather than an alert when nothing was edited; it reads the `_editHistory` entries
 * the server writes — a prediction edit, and the review API's for a Test Studio label
 * (`baselineEdits`, by email) — one row per changed field, newest first; an entry written
 * to both the prediction and the baseline is listed once; and an entry that changed no
 * field (a confirmation) adds no row. Given rows (the document's History report), it adds
 * a Section column and puts By last.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it } from 'vitest';

import EditorHistoryModal from '../EditorHistoryModal';
import FieldEditsTable, { fieldEditRows } from '../FieldEditsTable';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const savedWith = (entries: unknown[]) => ({ inference_result: { Name: 'Bob' }, _editHistory: entries });

/** The entry the server writes for a save of one section that changed two fields. */
const clientEntry = (timestamp: string) => ({
  timestamp,
  editedBy: 'alice',
  historyId: `h-${timestamp}`,
  predictionEdits: {
    changedFields: ['Name', 'Total'],
    changeCount: 2,
    diffs: { Name: { originalValue: 'Ann', newValue: 'Bob' }, Total: { originalValue: 10, newValue: 12 } },
  },
  baselineEdits: { changedFields: [], changeCount: 0, diffs: {} },
});

/** The entry the review API writes for a Test Studio label. */
const serverEntry = {
  timestamp: '2026-10-22T12:00:00Z',
  editedBy: 'ann',
  editedByEmail: 'ann@example.com',
  source: 'annotation-review',
  baselineEdits: { changedFields: ['total'], changeCount: 1, diffs: { total: { originalValue: '100.00', newValue: '105.00' } } },
};

const table = () => createWrapper(document.body).findTable()!;
const headers = () =>
  table()
    .findColumnHeaders()
    .map((h) => h.getElement().textContent);

describe('History › Field Edits', () => {
  it('is an empty table, not an alert, when nothing was edited', () => {
    render(<FieldEditsTable sectionData={{ inference_result: {} }} />, { wrapper: English });
    expect(table().findEmptySlot()!.getElement().textContent).toBe('No field has been edited in this section yet.');
    expect(createWrapper(document.body).findAlert()).toBeNull();
    expect(headers()).toEqual(['When', 'By', 'Field', 'From', 'To']);
  });

  it('lists each field a save on the edit screen changed, as it records them', () => {
    render(<FieldEditsTable sectionData={savedWith([clientEntry('2026-10-22T10:00:00Z')])} />, { wrapper: English });
    const rows = table().findRows();
    expect(rows).toHaveLength(2);
    const text = rows.map((r) => r.getElement().textContent);
    expect(text.find((t) => t?.includes('Name'))).toMatch(/alice.*Name.*Ann.*Bob/);
    expect(text.find((t) => t?.includes('Total'))).toMatch(/Total.*10.*12/);
  });

  it('lists a Test Studio label edit from the review API, by email, as a baseline edit', () => {
    render(<FieldEditsTable sectionData={savedWith([serverEntry])} />, { wrapper: English });
    expect(headers()).toEqual(['When', 'By', 'Field', 'From', 'To', 'Applies to']);
    expect(table().findRows()[0].getElement().textContent).toMatch(/ann@example\.com.*total.*100\.00.*105\.00.*Baseline/);
  });

  it('lists the newest edit first, and an entry in both files once', () => {
    const older = clientEntry('2026-10-22T09:00:00Z');
    const newer = clientEntry('2026-10-22T11:00:00Z');
    const rows = fieldEditRows(savedWith([older, newer]), savedWith([older]));
    expect(rows).toHaveLength(4);
    expect(rows[0].at).toBe('2026-10-22T11:00:00Z');
    expect(rows[3].at).toBe('2026-10-22T09:00:00Z');
  });

  it('lists a key a save changed outside the extracted values, with no values', () => {
    const entry = {
      timestamp: '2026-10-22T10:00:00Z',
      editedBy: 'alice',
      predictionEdits: { changedFields: [], changeCount: 0, diffs: {}, otherChangedKeys: ['document_class', 'metadata'] },
    };
    const rows = fieldEditRows(savedWith([entry]));
    expect(rows.map((r) => [r.field, r.hasValues, r.appliesTo])).toEqual([
      ['document_class', false, 'Prediction'],
      ['metadata', false, 'Prediction'],
    ]);
    expect(new Set(rows.map((r) => r.id)).size).toBe(2);
  });

  it('adds no row for an entry that changed no field', () => {
    const confirmed = { timestamp: '2026-10-22T10:00:00Z', editedBy: 'ann', source: 'annotation-review' };
    expect(fieldEditRows(savedWith([confirmed]))).toEqual([]);
  });

  it('lists given rows with a Section column, By last', () => {
    const row = { id: 'h1-0', at: '2026-10-22T10:00:00Z', by: 'ann@example.com', section: '2', field: 'Name', from: 'Ann', to: 'Bob' };
    render(<FieldEditsTable rows={[{ ...row, appliesTo: 'Prediction', hasValues: true }]} />, { wrapper: English });
    expect(headers()).toEqual(['When', 'Section', 'Field', 'From', 'To', 'By']);
    expect(table().findRows()[0].getElement().textContent).toMatch(/2.*Name.*Ann.*Bob.*ann@example\.com/);
  });

  it('is the Field Edits tab of History, beside Review Activity', () => {
    render(<EditorHistoryModal visible onDismiss={() => undefined} sectionData={savedWith([clientEntry('2026-10-22T10:00:00Z')])} />, {
      wrapper: English,
    });
    const tabs = createWrapper(document.body).findTabs()!;
    expect(tabs.findTabLinkByIndex(1)!.getElement().textContent).toBe('Field Edits');
    expect(tabs.findTabContent()!.findTable()!.findRows()).toHaveLength(2);
  });
});
