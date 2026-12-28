// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A language switch while the schema builder is open changes the language of its text, its
 * validation errors and its dialogs, and nothing else: the schema is not reported as edited, the
 * selection stays, the Add Attribute dialog keeps what was typed and the type that was chosen.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="editor" /> }));

import SchemaBuilder from '../SchemaBuilder';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const SCHEMA = [
  {
    id: 'bad',
    name: 'Bad',
    'x-aws-idp-document-type': true,
    attributes: { type: 'object', properties: { rows: { type: 'array', 'x-aws-idp-row-key': 'a' } }, required: [] },
  },
  { id: 'other', name: 'Other', attributes: { type: 'object', properties: {}, required: [] } },
] as never;

describe('SchemaBuilder language switch', () => {
  it('re-words the text and the validation errors and changes nothing else', async () => {
    const onChange = vi.fn();
    const onValidate = vi.fn();
    const view = renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} onChange={onChange} onValidate={onValidate} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await screen.findByText('⟦Schema Validation Errors⟧');
    const errorLine = () =>
      screen
        .getByText(/Schema Validation Errors/)
        .closest('[class*="awsui_root"]')!
        .querySelector('li')!.textContent;
    expect(errorLine()).toContain('/attributes/properties/rows/x-aws-idp-row-key⟦: ⟧⟦Row key is set on "⟧rows⟦", whose rows');

    // Select the class, open Add Attribute and pick the array type with something typed.
    fireEvent.click(screen.getAllByText('Bad')[0]);
    fireEvent.click(screen.getAllByRole('button', { name: '⟦Add Attribute⟧' })[0]);
    const modal = () =>
      createWrapper(document.body)
        .findAllModals()
        .find((m) => /Add Attribute/.test(m.findHeader().getElement().textContent ?? ''))!;
    fireEvent.change(modal().findContent().findInput()!.findNativeInput().getElement(), { target: { value: 'typedName' } });
    const select = createWrapper(modal().getElement()).findSelect()!;
    act(() => select.openDropdown());
    act(() => select.selectOptionByValue('array'));
    await screen.findByText('⟦Array Item Type⟧');

    const reportedBefore = onChange.mock.calls.length;
    const validateBefore = onValidate.mock.calls.length;
    const dirtyBefore = onChange.mock.calls.some(([, isDirty]) => isDirty === true);

    view.setLocale('en');

    // The text follows the switch: the header, the error line, the dialog.
    await screen.findByText('Schema Validation Errors');
    await waitFor(() =>
      expect(errorLine()).toMatch(
        /^Bad \/attributes\/properties\/rows\/x-aws-idp-row-key: Row key is set on "rows", whose rows are not objects/,
      ),
    );
    expect(await screen.findByText('Array Item Type')).toBeInTheDocument();

    // Nothing else changed: the schema is not reported again as edited, the typed name and the
    // type chosen are kept, the selection stays, and validation still reports the same problem.
    expect(onChange.mock.calls.length).toBe(reportedBefore);
    expect(onChange.mock.calls.some(([, isDirty]) => isDirty === true)).toBe(dirtyBefore);
    expect(onValidate.mock.calls.length).toBeGreaterThanOrEqual(validateBefore);
    expect(onValidate.mock.calls[onValidate.mock.calls.length - 1][0]).toBe(false);
    expect(modal().findContent().findInput()!.findNativeInput().getElement()).toHaveValue('typedName');
    expect(createWrapper(modal().getElement()).findAllSelects().length).toBe(2);
    expect(screen.getByText('Deselect class')).toBeInTheDocument();
  });
});

describe('SchemaBuilder language switch with a reference class chosen', () => {
  const openWithReference = async (type: 'object' | 'array', reference: string) => {
    const view = renderWithIntl(<SchemaBuilder initialSchema={SCHEMA} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await screen.findByText('⟦Schema Builder⟧');
    fireEvent.click(screen.getAllByText('Bad')[0]);
    fireEvent.click(screen.getAllByRole('button', { name: '⟦Add Attribute⟧' })[0]);
    const modal = () =>
      createWrapper(document.body)
        .findAllModals()
        .find((m) => /Add Attribute/.test(m.findHeader().getElement().textContent ?? ''))!;
    fireEvent.change(modal().findContent().findInput()!.findNativeInput().getElement(), { target: { value: 'typedName' } });
    const typeSelect = createWrapper(modal().getElement()).findSelect()!;
    act(() => typeSelect.openDropdown());
    act(() => typeSelect.selectOptionByValue(type));
    const reference$ = () => createWrapper(modal().getElement()).findAllSelects()[1];
    act(() => reference$().openDropdown());
    act(() => reference$().selectOptionByValue(reference));
    return { view, modal, trigger: () => reference$().findTrigger().getElement().textContent };
  };

  it('words the chosen inline / simple values option in the new language', async () => {
    const { view, modal, trigger } = await openWithReference('array', '');
    expect(trigger()).toContain('⟦📝 Simple values (string)⟧');
    view.setLocale('en');
    await waitFor(() => expect(trigger()).toContain('📝 Simple values (string)'));
    expect(trigger()).not.toContain('⟦');
    expect(modal().findContent().findInput()!.findNativeInput().getElement()).toHaveValue('typedName');
    // The choice itself is kept: a switch back words it in French again.
    view.setLocale('fr-CA');
    await waitFor(() => expect(trigger()).toContain('⟦📝 Simple values (string)⟧'));
  });

  it('keeps a chosen class and words the option that goes with a changed type', async () => {
    const { view, modal, trigger } = await openWithReference('object', '');
    expect(trigger()).toContain('⟦⚙️ Inline properties⟧');
    // Changing the type to a list re-words the same choice: the held value is the inline / simple one.
    const typeSelect = createWrapper(modal().getElement()).findSelect()!;
    act(() => typeSelect.openDropdown());
    act(() => typeSelect.selectOptionByValue('array'));
    expect(trigger()).toContain('⟦📝 Simple values (string)⟧');
    view.setLocale('en');
    await waitFor(() => expect(trigger()).toContain('📝 Simple values (string)'));
  });
});
