// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Pricing page under `fr-CA` with a marked catalog, in its JSON and YAML views and on
 * Import: the validation alert of invalid JSON and invalid YAML typed in the editor, and the
 * import error alert of a bad file, come from the catalog. The parser's own detail is allowed.
 */

import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import yaml from 'js-yaml';
import { I18n } from 'aws-amplify/utils';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
// An editor that reports what is typed, as Monaco does.
vi.mock('@monaco-editor/react', () => ({
  default: (p: { value?: string; onChange?: (v: string) => void }) => (
    <textarea data-testid="raw-editor" value={p.value} onChange={(e) => p.onChange?.(e.target.value)} />
  ),
}));

const state = vi.hoisted(() => ({
  hook: {} as Record<string, unknown>,
  pricing: { pricing: [{ name: 'textract/detect_document_text', units: [{ name: 'pages', price: '0.0015' }] }] },
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => state.hook }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import PricingLayout from '../PricingLayout';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const jsonDetail = (text: string): string => {
  try {
    JSON.parse(text);
  } catch (e) {
    return (e as Error).message;
  }
  throw new Error('valid JSON');
};
const yamlDetail = (text: string): string => {
  try {
    yaml.load(text);
  } catch (e) {
    return (e as Error).message;
  }
  throw new Error('valid YAML');
};

const BAD_JSON = '{ "pricing": [';
const BAD_YAML = 'pricing: [unclosed';

// Fixture data and Cloudscape's own French built-ins on the alerts and dialogs.
const DATA = [
  'Amazon Textract',
  'detect_document_text',
  'pages',
  '0.0015',
  'pricing',
  'YAML',
  'JSON',
  'abc',
  'Avertissement',
  'Erreur',
  "Ignorer l'alerte",
  'Effacer',
];

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

const setup = async () => {
  state.hook = {
    pricing: state.pricing,
    defaultPricing: state.pricing,
    nonChargeableUnits: {},
    loading: false,
    refreshing: false,
    error: null,
    fetchPricing: vi.fn(),
    updatePricing: vi.fn().mockResolvedValue(false),
    restoreDefaultPricing: vi.fn().mockResolvedValue(false),
  };
  const view = renderWithIntl(<PricingLayout />, fr);
  await screen.findByText(/⟦Pricing Configuration⟧/);
  return view;
};

/** Choose a view in the view switch by its marked name. */
const chooseView = (container: HTMLElement, name: string): void => {
  const dropdown = createWrapper(container).findButtonDropdown()!;
  act(() => dropdown.openDropdown());
  const item = dropdown.findItems().find((i) => i.getElement().textContent?.includes(name));
  if (!item) throw new Error(`no view ${name}`);
  act(() => item.click());
};

const alertWith = (container: HTMLElement, header: string) => {
  const found = createWrapper(container)
    .findAllAlerts()
    .find((a) => a.getElement().textContent?.includes(header));
  if (!found) throw new Error(`no alert ${header}`);
  return found.getElement();
};

describe('Pricing page views, import and Add dialog, fr-CA', () => {
  it.each([
    ['JSON', '⟦JSON View⟧', BAD_JSON, jsonDetail(BAD_JSON), '⟦Invalid JSON: ⟧'],
    ['YAML', '⟦YAML View⟧', BAD_YAML, yamlDetail(BAD_YAML), '⟦Invalid YAML: ⟧'],
  ])('shows the %s view and its invalid text alert from the catalog', async (_name, view, text, detail, message) => {
    const { container } = await setup();
    chooseView(container, view);
    fireEvent.change(await screen.findByTestId('raw-editor'), { target: { value: text } });

    await screen.findByText(/⟦Validation errors⟧/);
    const alert = alertWith(container, '⟦Validation errors⟧');
    expect(alert.textContent).toContain(message);
    expect(textOutsideCatalog(alert, { allowed: [...DATA, detail], attributes: ['aria-label'] })).toEqual([]);
  });

  it('words the note of prices that cannot be written as YAML from the catalog, in the language chosen now', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const dump = vi.spyOn(yaml, 'dump').mockImplementation(() => {
      throw new Error('boom');
    });
    try {
      const { container, setLocale } = await setup();
      chooseView(container, '⟦YAML View⟧');
      const editor = (await screen.findByTestId('raw-editor')) as HTMLTextAreaElement;
      // Set by the mount effect, before the fr-CA catalog has loaded: worded at render, it is French.
      expect(editor.value).toBe('⟦# Error converting to YAML⟧');
      setLocale('en');
      await waitFor(() => expect((screen.getByTestId('raw-editor') as HTMLTextAreaElement).value).toBe('# Error converting to YAML'));
    } finally {
      dump.mockRestore();
    }
  });

  it('shows the import error alert of a file that is not JSON from the catalog', async () => {
    const { container } = await setup();
    const input = document.getElementById('import-pricing-file') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File([BAD_JSON], 'pricing.json')] } });

    await screen.findByText(/⟦Import error⟧/);
    const alert = alertWith(container, '⟦Import error⟧');
    expect(alert.textContent).toContain('⟦Import failed: ⟧');
    expect(textOutsideCatalog(alert, { allowed: [...DATA, jsonDetail(BAD_JSON)], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the import error alert of a file that holds no object from the catalog', async () => {
    const { container } = await setup();
    const input = document.getElementById('import-pricing-file') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(['null'], 'pricing.json')] } });

    await screen.findByText(/⟦Import error⟧/);
    const alert = alertWith(container, '⟦Import error⟧');
    expect(alert.textContent).toContain('⟦Invalid pricing file format⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the bad price error of the Add Service/API dialog from the catalog', async () => {
    const { container } = await setup();
    fireEvent.click(
      createWrapper(container)
        .findAllButtons()
        .find((b) => b.getElement().textContent === '⟦Add Service/API⟧')!
        .getElement(),
    );
    const modal = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    // Inputs of the dialog: service name, unit name, unit price.
    const inputs = createWrapper(modal.getElement()).findAllInputs();
    act(() => inputs[2].setInputValue('abc'));

    await waitFor(() => expect(modal.getElement().textContent).toContain('⟦Enter a non-negative decimal number'));
    expect(textOutsideCatalog(modal.getElement(), { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('words the JSON parser error of the JSON view and of a JSON import in French, not as the parser wrote it', async () => {
    const { container } = await setup();
    chooseView(container, '⟦JSON View⟧');
    fireEvent.change(await screen.findByTestId('raw-editor'), { target: { value: BAD_JSON } });
    await screen.findByText(/⟦Validation errors⟧/);
    const alert = alertWith(container, '⟦Validation errors⟧');
    expect(alert.textContent).not.toContain(jsonDetail(BAD_JSON));
    expect(alert.textContent).toMatch(/⟦Invalid JSON: ⟧⟦[^⟧]+⟧/);
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);

    const input = document.getElementById('import-pricing-file') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File([BAD_JSON], 'pricing.json')] } });
    await screen.findByText(/⟦Import error⟧/);
    const importAlert = alertWith(container, '⟦Import error⟧');
    expect(importAlert.textContent).not.toContain(jsonDetail(BAD_JSON));
    expect(importAlert.textContent).toMatch(/⟦Import failed: ⟧⟦[^⟧]+⟧/);
    expect(textOutsideCatalog(importAlert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});
