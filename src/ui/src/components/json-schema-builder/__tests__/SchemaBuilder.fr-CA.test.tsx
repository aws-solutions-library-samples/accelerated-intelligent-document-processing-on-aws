// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Document Schema and Policy Schema builder page under `fr-CA` with a marked catalog: the
 * header and its Export menu, the selection bar, the class lists, the validation alert and the
 * Add Class, Add Attribute / Rule, Edit Class, Delete Class and Wipe All dialogs.
 *
 * The inspector (right column) is converted by another change and the five type labels of the
 * Attribute Type drop-down by the schemaConstants change, so the checks read the header, the class
 * column, the attribute list column and the dialogs, and name the type labels in `allowed`.
 * Class, attribute and rule names are data and stay as stored.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { X_AWS_IDP_DOCUMENT_TYPE } from '../../../constants/schemaConstants';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="editor" /> }));

import SchemaBuilder from '../SchemaBuilder';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const SCHEMA = [
  {
    id: 'class-invoice',
    name: 'Invoice',
    description: 'An invoice',
    [X_AWS_IDP_DOCUMENT_TYPE]: true,
    attributes: {
      type: 'object',
      properties: {
        InvoiceNumber: { type: 'string', description: 'The number' },
        Lines: { type: 'array', items: { $ref: '#/$defs/Line' } },
      },
      required: ['InvoiceNumber'],
    },
  },
  { id: 'class-line', name: 'Line', attributes: { type: 'object', properties: { Qty: { type: 'number' } }, required: [] } },
] as never;

const DATA = [
  // Class, attribute and rule names and descriptions, as stored.
  'Invoice',
  'Line',
  'An invoice',
  'The number',
  'InvoiceNumber',
  'Lines',
  'Qty',
  // JSON Schema types as stored.
  'string',
  'number',
  'array[',
  ']',
  // Cloudscape's own French built-ins: the information alert's icon label and the modal's close label.
  'Informations',
  'Fermer le modal',
  // Cloudscape's own French names of the error icon of a form field and the warning/error icon of an alert.
  'Erreur',
  'Avertissement',
];

const button = (re: RegExp) =>
  screen.getAllByRole('button').find((b) => re.test(b.textContent ?? '') || re.test(b.getAttribute('aria-label') ?? ''))!;

const dialog = (re: RegExp) =>
  waitFor(() => {
    const found = createWrapper(document.body)
      .findAllModals()
      .find((m) => re.test(m.findHeader().getElement().textContent ?? ''));
    if (!found) throw new Error('no such dialog');
    return found;
  });

/** The text of the page outside the inspector: the header, the class column and the attribute list. */
const pageParts = (container: HTMLElement): HTMLElement[] => {
  const wrapper = createWrapper(container);
  const grid = wrapper.findColumnLayout()!.getElement().querySelector('[class*="awsui_css-grid"]')!;
  // The class column and the attribute list; the inspector is the third column.
  return [wrapper.findHeader()!.getElement(), grid.children[0] as HTMLElement, grid.children[1] as HTMLElement];
};

describe('SchemaBuilder under fr-CA', () => {
  it('shows only catalog text in the header, the Export menu and the class list', async () => {
    const { container } = renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    for (const part of pageParts(container)) expect(textOutsideCatalog(part, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(screen.getByText(/⟦Classes \(⟧1⟦ document type⟧⟦\)⟧/)).toBeTruthy();
    expect(screen.getAllByText(/\d⟦ attributes?⟧/).length).toBeGreaterThan(0);
    act(() => createWrapper(container).findButtonDropdown()!.openDropdown());
    expect(textOutsideCatalog(document.body.querySelector('[role="menu"]')!, { allowed: DATA })).toEqual([]);
  });

  it('shows only catalog text in the selection bar once a class and an attribute are selected', async () => {
    const { container } = renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(screen.getAllByText('Invoice')[0]);
    await screen.findByText('⟦Deselect class⟧');
    const bar = screen.getByText('⟦Deselect class⟧').closest('[style*="sticky"]') as HTMLElement;
    expect(textOutsideCatalog(bar, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(screen.getByText('InvoiceNumber'));
    await screen.findByText('⟦Deselect attribute⟧');
    expect(textOutsideCatalog(bar, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(container).toBeTruthy();
  });

  it('shows only catalog text in the Policy Schema empty state', async () => {
    const { container } = renderWithIntl(
      <SchemaBuilder
        initialSchema={[{ id: 'p', name: 'Rules', attributes: { type: 'object', properties: {}, required: [] } }] as never}
        isRuleSchema
      />,
      FR_CA,
    );
    await screen.findByText('⟦No Rule Types⟧');
    expect(screen.getByText(/⟦No classes are marked as policy types\./)).toBeTruthy();
    expect(screen.getByText(/⟦No policy types yet\./)).toBeTruthy();
    expect(screen.getByText('⟦Add Policy Class⟧')).toBeTruthy();
    expect(textOutsideCatalog(createWrapper(container).findHeader()!.getElement(), { allowed: DATA, attributes: ['aria-label'] })).toEqual(
      [],
    );
  });

  it('shows only catalog text in the Add Class dialogs', async () => {
    renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(button(/⟦Add Class⟧/));
    let modal = await dialog(/⟦Add Class⟧/);
    await screen.findByText('⟦How would you like to create your class?⟧');
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(screen.getByText('⟦Custom Class⟧'));
    modal = await dialog(/⟦Add Custom Class⟧/);
    fireEvent.change(modal.findContent().find('input')!.getElement(), { target: { value: 'bad name!' } });
    expect((await screen.findAllByText('⟦Class name can only contain letters, numbers, hyphens, and underscores⟧')).length).toBeGreaterThan(
      0,
    );
    expect(textOutsideCatalog(modal.getElement(), { allowed: [...DATA, 'bad name!'], attributes: ['aria-label', 'placeholder'] })).toEqual(
      [],
    );
    fireEvent.click(within(modal.getElement()).getByText('⟦Back⟧'));
    fireEvent.click(await screen.findByText('⟦Standard Class⟧'));
    modal = await dialog(/⟦Import Standard Class⟧/);
    await screen.findByText(/⟦Import Selected \(⟧0⟦\)⟧/);
  });

  it('shows only catalog text in the Add Attribute dialog and its type drop-downs', async () => {
    renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(screen.getAllByText('Invoice')[0]);
    fireEvent.click(button(/⟦Add Attribute⟧/));
    const modal = await dialog(/⟦Add Attribute⟧/);
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label', 'placeholder'] })).toEqual([]);
    // The drop-down shows the default type (string) and, once object or array is chosen, the reference class drop-down.
    const select = createWrapper(modal.getElement()).findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('array'));
    await screen.findByText('⟦Array Item Type⟧');
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label', 'placeholder'] })).toEqual([]);
    const reference = createWrapper(modal.getElement()).findAllSelects()[1];
    act(() => reference.openDropdown());
    expect(textOutsideCatalog(document.body.querySelector('[role="listbox"]')!, { allowed: [...DATA, '🔗 Line'] })).toEqual([]);
  });

  it('shows only catalog text in the Edit, Delete and Wipe All dialogs', async () => {
    const { container } = renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(screen.getByRole('button', { name: '⟦Edit ⟧Invoice' }));
    let modal = await dialog(/⟦Edit Class⟧/);
    expect(textOutsideCatalog(modal.getElement(), { allowed: [...DATA], attributes: ['aria-label', 'placeholder'] })).toEqual([]);
    fireEvent.click(within(modal.getElement()).getByText('⟦Cancel⟧'));
    fireEvent.click(screen.getByRole('button', { name: '⟦Delete ⟧Invoice' }));
    modal = await dialog(/⟦Delete Class⟧/);
    expect(within(modal.getElement()).getByText(/⟦This class has /)).toBeTruthy();
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within(modal.getElement()).getByText('⟦Cancel⟧'));
    fireEvent.click(button(/⟦Wipe All⟧/));
    modal = await dialog(/⟦Wipe All Document Classes⟧/);
    expect(within(modal.getElement()).getByText(/⟦all ⟧2⟦ document classes⟧/)).toBeTruthy();
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(container).toBeTruthy();
  });

  it("shows only catalog text in the Policy Schema tab's Add Policy Class and Add Rule dialogs and the drop-downs they hold", async () => {
    const policy = [
      { id: 'p1', name: 'Rules', [X_AWS_IDP_DOCUMENT_TYPE]: true, attributes: { type: 'object', properties: {}, required: [] } },
      { id: 'p2', name: 'Options', attributes: { type: 'object', properties: {}, required: [] } },
    ] as never;
    renderWithIntl(<SchemaBuilder initialSchema={policy} isRuleSchema />, FR_CA);
    await screen.findByText('⟦Schema Builder⟧');
    // Class names and the typed name, as stored; Cloudscape's own French "Selected" prefix of the chosen option in an opened drop-down.
    const dialogData = [...DATA, 'Rules', 'Options', 'bad name!', '🔗 Options', 'Sélectionné'];

    // Add Policy Class opens straight on the name form (there is no choice of how to create a policy class).
    fireEvent.click(screen.getAllByRole('button', { name: '⟦Add Policy Class⟧' })[0]);
    const classDialog = await dialog(/⟦Add Policy Class⟧/);
    await screen.findByText('⟦Policy Class Name⟧');
    expect(within(classDialog.getElement()).getByText('⟦A unique name for this rule class⟧')).toBeTruthy();
    expect(within(classDialog.getElement()).getByPlaceholderText('⟦e.g., ComplianceRules, SafetyChecks⟧')).toBeTruthy();
    fireEvent.change(classDialog.findContent().find('input')!.getElement(), { target: { value: 'bad name!' } });
    expect((await screen.findAllByText('⟦Class name can only contain letters, numbers, hyphens, and underscores⟧')).length).toBeGreaterThan(
      0,
    );
    expect(textOutsideCatalog(classDialog.getElement(), { allowed: dialogData, attributes: ['aria-label', 'placeholder'] })).toEqual([]);
    fireEvent.click(within(classDialog.getElement()).getByText('⟦Cancel⟧'));

    // Add Rule needs a selected class; its type and reference drop-downs are opened too.
    fireEvent.click(screen.getAllByText('Rules')[0]);
    fireEvent.click(screen.getAllByRole('button', { name: '⟦Add Rule⟧' })[0]);
    const ruleDialog = await dialog(/⟦Add Rule⟧/);
    for (const text of ['⟦Rule Name⟧', '⟦The rule name⟧', '⟦Rule Output Data Type⟧', '⟦The type of data this rule validates⟧']) {
      expect(within(ruleDialog.getElement()).getByText(text)).toBeTruthy();
    }
    expect(within(ruleDialog.getElement()).getByPlaceholderText('⟦e.g., checkCompliance, validateSafety⟧')).toBeTruthy();
    expect(textOutsideCatalog(ruleDialog.getElement(), { allowed: dialogData, attributes: ['aria-label', 'placeholder'] })).toEqual([]);
    const typeSelect = createWrapper(ruleDialog.getElement()).findSelect()!;
    act(() => typeSelect.openDropdown());
    expect(textOutsideCatalog(document.body.querySelector('[role="listbox"]')!, { allowed: dialogData })).toEqual([]);
    act(() => typeSelect.selectOptionByValue('object'));
    await screen.findByText('⟦Object Type⟧');
    const reference = createWrapper(ruleDialog.getElement()).findAllSelects()[1];
    act(() => reference.openDropdown());
    expect(textOutsideCatalog(document.body.querySelector('[role="listbox"]')!, { allowed: dialogData })).toEqual([]);
    act(() => reference.selectOptionByValue(''));
    expect(textOutsideCatalog(ruleDialog.getElement(), { allowed: dialogData, attributes: ['aria-label', 'placeholder'] })).toEqual([]);
  });

  it('shows the Wipe All dialog of the Policy Schema tab', async () => {
    renderWithIntl(
      <SchemaBuilder
        initialSchema={[{ id: 'p', name: 'Rules', attributes: { type: 'object', properties: {}, required: [] } }] as never}
        isRuleSchema
      />,
      FR_CA,
    );
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(button(/⟦Wipe All⟧/));
    const modal = await dialog(/⟦Wipe All Rule Classes⟧/);
    expect(within(modal.getElement()).getByText(/⟦the only policy class⟧/)).toBeTruthy();
    expect(within(modal.getElement()).getByText('⟦All policy classes and their attributes will be permanently removed.⟧')).toBeTruthy();
  });

  it('shows the validation errors in the catalog frame', async () => {
    const onValidate = vi.fn();
    const bad = [
      {
        id: 'x',
        name: 'Bad',
        attributes: { type: 'object', properties: { rows: { type: 'array', 'x-aws-idp-row-key': 'a' } }, required: [] },
      },
    ];
    renderWithIntl(<SchemaBuilder initialSchema={bad as never} onValidate={onValidate} />, FR_CA);
    await screen.findByText('⟦Schema Validation Errors⟧');
    expect(
      screen.getByText(
        (_, el) => el?.tagName === 'LI' && (el.textContent ?? '').includes('/attributes/properties/rows/x-aws-idp-row-key⟦: ⟧⟦A row key'),
      ),
    ).toBeTruthy();
  });
});
