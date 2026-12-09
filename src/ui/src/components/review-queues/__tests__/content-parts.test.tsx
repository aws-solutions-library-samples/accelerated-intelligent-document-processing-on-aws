// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A case item's content parts, by type: the reason as a notice; facts, line items, checks,
 * earlier results and totals as tables with the columns their rows fill; a quote with where
 * it is from; a draft as text, or a text box its holder edits when the part allows it; and
 * documents, the first open in the viewer and the others when opened. A part of another
 * type, or with nothing to show, shows nothing.
 */

import React from 'react';
import { act, fireEvent, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import ContentParts, { parseContentParts, type ContentPart } from '../ContentParts';

vi.mock('../../document-viewer/FileViewer', () => ({
  default: ({ objectKey }: { objectKey: string }) => <div data-testid="file-viewer">{objectKey}</div>,
}));

const show = (parts: ContentPart[], props: Partial<React.ComponentProps<typeof ContentParts>> = {}) => {
  renderWithIntl(<ContentParts parts={parts} drafts={{}} {...props} />);
  return createWrapper(document.body);
};

/** A table's headers, and its rows as their cells' text. */
const table = (page: ReturnType<typeof show>, index = 0) => {
  const t = page.findAllTables()[index];
  return {
    title: t.findHeaderSlot()!.getElement().textContent,
    headers: t.findColumnHeaders().map((h) => h.getElement().textContent),
    rows: t.findRows().map((_, r) => t.findBodyCell(r + 1, 1)!.getElement().parentElement!.textContent),
    cell: (row: number, column: number) => t.findBodyCell(row, column)!.getElement(),
  };
};

describe('content parts', () => {
  it('shows the reason as a notice, from its text or as the text itself', () => {
    const page = show([
      { type: 'reason', data: { text: 'Dental cleaning, $95: no rule covers it' } },
      { type: 'reason', data: 'A second reason' },
    ]);
    const alerts = page.findAllAlerts();
    expect(alerts.map((a) => a.findContent().getElement().textContent)).toEqual([
      'Dental cleaning, $95: no rule covers it',
      'A second reason',
    ]);
    expect(alerts[0].getElement().innerHTML).toContain('warning');
  });

  it('shows facts as a table of names and values, under their own heading when they give one', () => {
    const page = show([
      {
        type: 'facts',
        data: {
          items: [
            { label: 'Clinic', value: 'Happy Paws' },
            { label: 'Pet', value: 'Biscuit' },
          ],
        },
      },
      { type: 'facts', data: { title: 'Plan terms', items: [{ label: 'Deductible', value: '250.00' }] } },
    ]);
    expect(table(page)).toMatchObject({ title: 'Facts', headers: ['Name', 'Value'], rows: ['ClinicHappy Paws', 'PetBiscuit'] });
    expect(table(page, 1)).toMatchObject({ title: 'Plan terms', rows: ['Deductible250.00'] });
  });

  it('shows line items with the columns their rows fill, a highlighted row in bold', () => {
    const page = show([
      {
        type: 'line_items',
        data: {
          items: [
            { description: 'Exam', amount: '65.00' },
            { description: 'Dental prophylaxis', amount: 95, note: 'No rule covers it', highlight: true },
          ],
        },
      },
    ]);
    const lines = table(page);
    expect(lines).toMatchObject({
      title: 'Line items',
      headers: ['Item', 'Amount', 'Note'],
      rows: ['Exam65.00', 'Dental prophylaxis95No rule covers it'],
    });
    expect(lines.cell(2, 2).querySelector('[class*="font-weight-bold"]')).not.toBeNull();
    expect(lines.cell(1, 2).querySelector('[class*="font-weight-bold"]')).toBeNull();
  });

  it('shows checks, earlier results and totals as tables, a passed check as Yes or No', () => {
    const page = show([
      {
        type: 'checks',
        data: {
          items: [
            { label: 'Within the limit', passed: true },
            { label: 'Waiting period', passed: false, reason: '12 days left' },
          ],
        },
      },
      { type: 'prior_results', data: { items: [{ title: 'Case C-1001', outcome: 'approved' }] } },
      { type: 'totals', data: { items: [{ label: 'Deductible', used: '120.00', limit: '250.00' }] } },
    ]);
    expect(table(page)).toMatchObject({
      title: 'Checks',
      headers: ['Check', 'Passed', 'Reason'],
      rows: ['Within the limitYes', 'Waiting periodNo12 days left'],
    });
    expect(table(page, 1)).toMatchObject({ title: 'Earlier results', headers: ['Item', 'Outcome'], rows: ['Case C-1001approved'] });
    expect(table(page, 2)).toMatchObject({ title: 'Totals', headers: ['Name', 'Used', 'Limit'], rows: ['Deductible120.00250.00'] });
  });

  it('shows a quote with where it is from', () => {
    show([
      {
        type: 'citation',
        data: { title: "The customer's attestation", text: 'Biscuit ate a sock.\nThe vet removed it.', source: 'Claim packet', page: 2 },
      },
      { type: 'citation', data: { text: 'Dental cleaning is covered.', section: '3.2' } },
    ]);
    expect(screen.getByText("The customer's attestation")).toBeTruthy();
    expect(screen.getByText('Claim packet, Page 2')).toBeTruthy();
    // Its line breaks kept.
    expect(screen.getByText('Biscuit ate a sock. The vet removed it.').textContent).toBe('Biscuit ate a sock.\nThe vet removed it.');
    expect(screen.getByText('Quote')).toBeTruthy();
    expect(screen.getByText('Section 3.2')).toBeTruthy();
  });

  it('shows a draft as text unless the holder may edit it, and the edited text over the draft', () => {
    const onDraft = vi.fn();
    const letter = { type: 'draft', data: { name: 'letter', label: 'Letter to the clinic', text: 'Dear clinic', editable: true } };
    const fixed = { type: 'draft', data: { name: 'summary', text: 'Fixed text', editable: false } };
    let page = show([letter, fixed], { drafts: { letter: 'Dear Dr Lee' }, onDraft });
    const box = page.findTextarea()!;
    expect(page.findAllTextareas()).toHaveLength(1);
    expect(box.getTextareaValue()).toBe('Dear Dr Lee');
    expect(screen.getByText('You can edit this text. Your version goes to the workflow with your answers.')).toBeTruthy();
    expect(screen.getByText('Draft')).toBeTruthy();
    expect(screen.getByText('Fixed text')).toBeTruthy();
    act(() => box.setTextareaValue('Dear Dr Lee, please send the notes.'));
    expect(onDraft).toHaveBeenCalledWith('letter', 'Dear Dr Lee, please send the notes.');

    document.body.innerHTML = '';
    page = show([letter]);
    expect(page.findTextarea()).toBeNull();
    expect(screen.getByText('Dear clinic')).toBeTruthy();
  });

  it("opens the first document's pages and the others when chosen", () => {
    const page = show([
      { type: 'document', data: { key: 'claims/1042/bill.pdf', label: 'Vet bill' } },
      { type: 'document', data: { key: 'claims/1042/notes.pdf' } },
    ]);
    expect(screen.getAllByTestId('file-viewer').map((v) => v.textContent)).toEqual(['claims/1042/bill.pdf']);
    const [bill, notes] = page.findAllExpandableSections();
    expect(bill.findHeaderText()!.getElement().textContent).toBe('Vet bill');
    expect(notes.findHeaderText()!.getElement().textContent).toBe('Document');
    fireEvent.click(notes.findExpandButton().getElement());
    expect(screen.getAllByTestId('file-viewer').map((v) => v.textContent)).toEqual(['claims/1042/bill.pdf', 'claims/1042/notes.pdf']);
  });

  it('shows nothing for a part of another type, or with nothing to show', () => {
    const page = show([
      { type: 'chart', data: { items: [{ label: 'x' }] } },
      { type: 'facts', data: { items: [] } },
      { type: 'citation', data: { title: 'No quote' } },
      { type: 'document', data: { label: 'No key' } },
      { type: 'reason', data: { cite: '3.2' } },
    ]);
    expect(page.findAllTables()).toHaveLength(0);
    expect(page.findAllAlerts()).toHaveLength(0);
    expect(page.findAllExpandableSections()).toHaveLength(0);
    expect(document.body.textContent).toBe('');
  });

  it('reads the parts the API sends, and nothing else', () => {
    expect(parseContentParts('[{"type":"reason","data":"Why"},3,{"data":{}}]')).toEqual([
      { type: 'reason', data: 'Why' },
      { type: '', data: {} },
    ]);
    expect(parseContentParts(null)).toEqual([]);
    expect(parseContentParts('{"type":"reason"}')).toEqual([]);
  });
});
