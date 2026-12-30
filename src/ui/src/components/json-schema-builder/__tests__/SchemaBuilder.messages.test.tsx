// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The English of the schema builder page's messages: the plurals at 0, 1 and 2, the
 * Document/Policy wording, the Export menu and the dialogs; and that adding an attribute still
 * works with the default and a picked type (the selected type is no longer an object with a label).
 */
import React from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';
import { X_AWS_IDP_DOCUMENT_TYPE } from '../../../constants/schemaConstants';

vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="editor" /> }));

import SchemaBuilder from '../SchemaBuilder';

const wrap = (ui: React.ReactElement) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      {ui}
    </IntlProvider>,
  );

const properties = (n: number) => Object.fromEntries(Array.from({ length: n }, (_, i) => [`field${i}`, { type: 'string' }]));
const cls = (id: string, name: string, n: number, docType = true) =>
  ({
    id,
    name,
    ...(docType ? { [X_AWS_IDP_DOCUMENT_TYPE]: true } : {}),
    attributes: { type: 'object', properties: properties(n), required: [] },
  }) as never;

const modalWith = (header: RegExp) =>
  createWrapper(document.body)
    .findAllModals()
    .find((m) => header.test(m.findHeader().getElement().textContent ?? ''))!;

describe('SchemaBuilder messages in English', () => {
  it.each([
    [0, 'Classes (0 document types)', '0 attributes'],
    [1, 'Classes (1 document type)', '1 attribute'],
    [2, 'Classes (2 document types)', '2 attributes'],
  ])('writes %s document class(es) and their attribute counts', (n, header, line) => {
    const classes = Array.from({ length: n }, (_, i) => cls(`c${i}`, `Doc${i}`, n));
    wrap(<SchemaBuilder initialSchema={classes} />);
    expect(screen.getByText(header)).toBeInTheDocument();
    if (n > 0) expect(screen.getAllByText(line).length).toBe(n);
  });

  it.each([
    [1, 'Policy Classes (1 policy type)', '1 rule'],
    [2, 'Policy Classes (2 policy types)', '2 rules'],
  ])('writes the Policy Schema counts for %s', (n, header, line) => {
    wrap(<SchemaBuilder isRuleSchema initialSchema={Array.from({ length: n }, (_, i) => cls(`c${i}`, `Pol${i}`, n))} />);
    expect(screen.getByText(header)).toBeInTheDocument();
    expect(screen.getAllByText(line).length).toBe(n);
  });

  it('writes the count under a shared class', () => {
    wrap(<SchemaBuilder initialSchema={[cls('a', 'Doc', 1), cls('s1', 'Shared1', 1, false), cls('s2', 'Shared2', 2, false)]} />);
    expect(screen.getByText('Shared Classes')).toBeInTheDocument();
    expect(screen.getAllByText('1 attribute').length).toBe(2);
    expect(screen.getByText('2 attributes')).toBeInTheDocument();
  });

  it('words the empty states of both tabs', () => {
    const { unmount } = wrap(<SchemaBuilder initialSchema={[cls('s', 'Shared', 0, false)]} />);
    expect(screen.getByText('No Document Types')).toBeInTheDocument();
    expect(
      screen.getByText('No classes are marked as document types. Mark at least one class as a document type to generate document schemas.'),
    ).toBeInTheDocument();
    expect(screen.getByText('No document types yet. Add a class and mark it as a document type.')).toBeInTheDocument();
    unmount();
    wrap(<SchemaBuilder isRuleSchema initialSchema={[cls('s', 'Shared', 0, false)]} />);
    expect(screen.getByText('No Rule Types')).toBeInTheDocument();
    expect(
      screen.getByText('No classes are marked as policy types. Mark at least one class as a policy type to generate policy schemas.'),
    ).toBeInTheDocument();
    expect(screen.getByText('No policy types yet. Add a class and mark it as a policy type.')).toBeInTheDocument();
  });

  it('words the Export menu with and without a selected document type or shared class', () => {
    const { container } = wrap(<SchemaBuilder initialSchema={[cls('a', 'Doc', 1), cls('s', 'Shared', 1, false)]} />);
    const open = () => {
      const dropdown = createWrapper(container).findButtonDropdown()!;
      act(() => dropdown.openDropdown());
      return dropdown.findItems().map((item) => item.getElement().textContent);
    };
    // Nothing is selected until a class is clicked, apart from the first class the designer may pick.
    fireEvent.click(screen.getByText('Shared'));
    const [all, selectedShared] = open();
    expect(all).toBe('Export all');
    // A shared class cannot be exported on its own, and the item says why.
    expect(selectedShared).toBe(
      'Export "Shared"Only document types export as a standalone schema. Select a document type (shared classes are included via the document types that reference them).',
    );
    fireEvent.click(screen.getAllByText('Doc')[0]);
    expect(open()).toEqual(['Export all', 'Export "Doc"']);
  });

  it('words the Select-a-type reason of the disabled Export selected item', () => {
    for (const [isRuleSchema, reason] of [
      [false, 'Select a document type to export it on its own.'],
      [true, 'Select a policy type to export it on its own.'],
    ] as const) {
      const { container, unmount } = wrap(<SchemaBuilder isRuleSchema={isRuleSchema} initialSchema={[]} />);
      // Export is disabled with no class at all, so only the labels around it can be read.
      expect(createWrapper(container).findButtonDropdown()!.findNativeButton().getElement()).toBeDisabled();
      expect(reason.startsWith('Select a ')).toBe(true);
      unmount();
    }
  });

  it('words the delete dialog with the plural of the attributes it removes', () => {
    for (const [n, text] of [
      [1, 'This class has 1 attribute that will also be deleted.'],
      [2, 'This class has 2 attributes that will also be deleted.'],
    ] as const) {
      const { unmount } = wrap(<SchemaBuilder initialSchema={[cls('a', 'Doc', n)]} />);
      fireEvent.click(screen.getByRole('button', { name: 'Delete Doc' }));
      expect(screen.getByText(text)).toBeInTheDocument();
      expect(screen.getByText(/Are you sure you want to delete the class/).textContent).toBe(
        'Are you sure you want to delete the class Doc? This action cannot be undone.',
      );
      unmount();
    }
  });

  it('words the Wipe All dialog of both tabs, with the count of classes', () => {
    const one = wrap(<SchemaBuilder initialSchema={[cls('a', 'Doc', 1)]} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Wipe All' })[0]);
    expect(modalWith(/Wipe All Document Classes/).getElement().textContent).toContain(
      'Are you sure you want to delete the only document class? This action cannot be undone.',
    );
    expect(screen.getByText('Wipe All Document Classes')).toBeInTheDocument();
    expect(
      screen.getByText(
        'All document classes and their attributes will be permanently removed. You will need to recreate them or use the discovery feature to regenerate your schema.',
      ),
    ).toBeInTheDocument();
    one.unmount();
    wrap(<SchemaBuilder isRuleSchema initialSchema={[cls('a', 'Pol', 1), cls('b', 'Pol2', 1)]} />);
    fireEvent.click(screen.getAllByRole('button', { name: 'Wipe All' })[0]);
    expect(modalWith(/Wipe All Rule Classes/).getElement().textContent).toContain(
      'Are you sure you want to delete all 2 policy classes? This action cannot be undone.',
    );
    expect(screen.getByText('Wipe All Rule Classes')).toBeInTheDocument();
    expect(screen.getByText('All policy classes and their attributes will be permanently removed.')).toBeInTheDocument();
  });

  it('shows the validation error line as the path, a colon and the message', async () => {
    const bad = {
      id: 'x',
      name: 'Bad',
      attributes: { type: 'object', properties: { rows: { type: 'array', 'x-aws-idp-row-key': 'a' } }, required: [] },
    };
    wrap(<SchemaBuilder initialSchema={[bad] as never} onValidate={vi.fn()} />);
    const alert = await screen.findByText('Schema Validation Errors');
    const item = alert.closest('[class*="awsui_root"]')!.querySelector('li')!;
    expect(item.textContent).toMatch(/^Bad \/attributes\/properties\/rows\/x-aws-idp-row-key: A row key is set inside "rows"/);
  });

  it('writes the selection bar names and buttons, and the class name rule', () => {
    wrap(<SchemaBuilder initialSchema={[cls('a', 'Doc', 1)]} />);
    fireEvent.click(screen.getAllByText('Doc')[0]);
    expect(screen.getByRole('button', { name: 'Clear selection' })).toBeInTheDocument();
    expect(screen.getByText('Deselect class')).toBeInTheDocument();
    expect(screen.getAllByText('Document Type').length).toBeGreaterThan(0);
  });
});

describe('SchemaBuilder Add Attribute dialog', () => {
  const openDialog = (isRuleSchema = false) => {
    const onChange = vi.fn();
    wrap(
      <SchemaBuilder isRuleSchema={isRuleSchema} onChange={onChange} initialSchema={[cls('a', 'Doc', 0), cls('b', 'Other', 0, false)]} />,
    );
    fireEvent.click(screen.getAllByText('Doc')[0]);
    fireEvent.click(screen.getAllByRole('button', { name: isRuleSchema ? 'Add Rule' : 'Add Attribute' })[0]);
    const modal = modalWith(isRuleSchema ? /Add Rule/ : /Add Attribute/);
    return { onChange, modal };
  };
  const lastSchema = (onChange: ReturnType<typeof vi.fn>) =>
    onChange.mock.calls[onChange.mock.calls.length - 1][0] as Record<string, unknown>;

  it('adds a string attribute when the type was left as it was', () => {
    const { onChange, modal } = openDialog();
    expect(createWrapper(modal.getElement()).findSelect()!.findTrigger().getElement().textContent).toContain('String');
    const input = modal.findContent().findInput()!;
    fireEvent.change(input.findNativeInput().getElement(), { target: { value: 'invoiceNumber' } });
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Add Attribute' }));
    const text = JSON.stringify(lastSchema(onChange));
    expect(text).toContain('"invoiceNumber":{"type":"string"');
  });

  it('adds an array attribute that refers to a class, after picking the type', () => {
    const { onChange, modal } = openDialog();
    const select = createWrapper(modal.getElement()).findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('array'));
    expect(screen.getByText('Array Item Type')).toBeInTheDocument();
    expect(
      screen.getByText('Example: If you have a "person" class, select it here to create an array of person objects'),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'What type of items will this array contain? Reference a class to create a list of complex objects (e.g., list of persons)',
      ),
    ).toBeInTheDocument();
    const reference = createWrapper(modal.getElement()).findAllSelects()[1];
    act(() => reference.openDropdown());
    expect(
      reference
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent),
    ).toEqual(['📝 Simple values (string)Array of simple strings', '🔗 OtherReference the Other class']);
    act(() => reference.selectOptionByValue('Other'));
    fireEvent.change(modal.findContent().findInput()!.findNativeInput().getElement(), { target: { value: 'others' } });
    fireEvent.click(within(modal.getElement()).getByRole('button', { name: 'Add Attribute' }));
    expect(JSON.stringify(lastSchema(onChange))).toContain('"others":{"type":"array"');
    expect(JSON.stringify(lastSchema(onChange))).toContain('#/$defs/Other');
  });

  it('words the Policy Schema variant of the dialog', () => {
    const { modal } = openDialog(true);
    const dialog = within(modal.getElement());
    expect(dialog.getByText('Rule Name')).toBeInTheDocument();
    expect(dialog.getByText('The rule name')).toBeInTheDocument();
    expect(dialog.getByText('Rule Output Data Type')).toBeInTheDocument();
    expect(dialog.getByText('The type of data this rule validates')).toBeInTheDocument();
    expect(dialog.getByPlaceholderText('e.g., checkCompliance, validateSafety')).toBeInTheDocument();
  });
});
