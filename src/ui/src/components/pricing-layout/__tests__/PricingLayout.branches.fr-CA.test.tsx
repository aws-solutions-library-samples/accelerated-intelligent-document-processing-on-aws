// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Pricing page under `fr-CA` with a marked catalog, on the branches the other tests do not
 * reach: the success and syncing alerts, the heading a non-admin sees, the invalid-price texts on the
 * page and in the Add dialog, and the reasons shown on the two disabled buttons of a default price row.
 * Each text comes from the catalog.
 */

import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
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

// Stable objects: the page re-syncs its views whenever the hook returns a new one.
const state = vi.hoisted(() => ({
  hook: {} as Record<string, unknown>,
  isAdmin: true,
  pricing: {
    pricing: [
      { name: 'bedrock/us.amazon.nova-pro-v1:0', units: [{ name: 'inputTokens', price: '0.003' }] },
      { name: 'textract/detect_document_text', units: [{ name: 'pages', price: '0.0015' }] },
    ],
  },
  badPricing: {
    pricing: [{ name: 'zeta/api', units: [{ name: 'widgets', price: 'abc' }] }],
  },
  defaults: {
    pricing: [
      { name: 'bedrock/us.amazon.nova-pro-v1:0', units: [{ name: 'inputTokens', price: '0.002' }] },
      { name: 'textract/detect_document_text', units: [{ name: 'pages', price: '0.0015' }] },
    ],
  },
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => state.hook }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: state.isAdmin, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import PricingLayout from '../PricingLayout';

const setHook = (overrides: Record<string, unknown> = {}, pricing: unknown = state.pricing): void => {
  state.hook = {
    pricing,
    defaultPricing: state.defaults,
    nonChargeableUnits: {},
    loading: false,
    refreshing: false,
    error: null,
    fetchPricing: vi.fn(),
    updatePricing: vi.fn().mockResolvedValue(false),
    restoreDefaultPricing: vi.fn().mockResolvedValue(false),
    ...overrides,
  };
};

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const DATA = [
  // Fixture data shown as it is.
  'Amazon Bedrock',
  'Amazon Textract',
  'Zeta',
  'zeta/api',
  'us.amazon.nova-pro-v1:0',
  'detect_document_text',
  'api',
  'widgets',
  '0.003',
  '0.0015',
  'abc',
  'pricing',
  'YAML',
  'JSON',
  // Cloudscape's own French built-ins on the alerts, the page and the dialog.
  'Erreur',
  'Avertissement',
  'Informations',
  'Réussi',
  "Ignorer l'alerte",
  'Effacer',
  // Cloudscape's French name for the spinner in the syncing alert.
  'Chargement',
];

afterEach(() => {
  cleanup();
  state.isAdmin = true;
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

const setup = async (overrides: Record<string, unknown> = {}, pricing: unknown = state.pricing) => {
  setHook(overrides, pricing);
  const view = renderWithIntl(<PricingLayout />, fr);
  await screen.findByText(/⟦Pricing Configuration⟧|⟦View Pricing⟧/);
  return view;
};

function visibleModal(): HTMLElement {
  const open = createWrapper(document.body)
    .findAllModals()
    .find((m) => m.isVisible());
  if (!open) throw new Error('no dialog is open');
  return open.getElement();
}

const clickButtonByText = (root: HTMLElement, text: string): void => {
  const found = createWrapper(root)
    .findAllButtons()
    .find((b) => b.getElement().textContent === text);
  if (!found) throw new Error(`no button ${text}`);
  fireEvent.click(found.getElement());
};

/** Choose a view in the view switch by its marked name. */
const chooseView = (container: HTMLElement, name: string): void => {
  const dropdown = createWrapper(container).findButtonDropdown()!;
  act(() => dropdown.openDropdown());
  const item = dropdown.findItems().find((i) => i.getElement().textContent?.includes(name));
  if (!item) throw new Error(`no view ${name}`);
  act(() => item.click());
};

const SAVE_ERROR_HEADER = '⟦Error saving pricing⟧';

/** The alert of `root` whose text includes `text`. */
const alertWith = (root: HTMLElement, text: string): HTMLElement => {
  const found = createWrapper(root)
    .findAllAlerts()
    .find((a) => a.getElement().textContent?.includes(text));
  if (!found) throw new Error(`no alert with ${text}`);
  return found.getElement();
};

describe('Pricing page branches, fr-CA', () => {
  it('shows the savedHeader alert from the catalog when the save succeeds', async () => {
    const { container } = await setup({ updatePricing: vi.fn().mockResolvedValue(true) });
    clickButtonByText(container, '⟦Save changes⟧');
    await screen.findByText('⟦Pricing saved successfully⟧');
    const alert = alertWith(container, '⟦Pricing saved successfully⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the syncingHeader alert from the catalog while the prices refresh', async () => {
    const { container } = await setup({ refreshing: true });
    await screen.findByText('⟦Syncing pricing...⟧');
    const alert = alertWith(container, '⟦Syncing pricing...⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the headingViewer heading from the catalog to a user who is not an admin', async () => {
    state.isAdmin = false;
    const { container } = await setup();
    await screen.findByText('⟦View Pricing⟧');
    expect(container.textContent).not.toContain('⟦Pricing Configuration⟧');
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the invalidPricesHeader warning from the catalog on the page for a price that is not valid', async () => {
    const { container } = await setup({}, state.badPricing);
    await screen.findByText('⟦Invalid prices⟧');
    const alert = alertWith(container, '⟦Invalid prices⟧');
    expect(alert.textContent).toContain('" is not a valid price.');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the invalid-price error from the catalog in the Add dialog for a price that is not valid', async () => {
    const { container } = await setup();
    clickButtonByText(container, '⟦Add Service/API⟧');
    const add = visibleModal();
    const price = add.querySelector('input[aria-label="⟦Unit price⟧"]')!;
    expect(price).toBeTruthy();
    fireEvent.change(price, { target: { value: 'abc' } });
    await waitFor(() =>
      expect(add.textContent).toContain('⟦Enter a non-negative decimal number with no spaces, such as 0.0015 or 6.0E-8.⟧'),
    );
    expect(textOutsideCatalog(add, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the two disabledReason texts from the catalog on the buttons of a default price row', async () => {
    const { container } = await setup();
    createWrapper(container)
      .findAllExpandableSections()
      .forEach((s) => fireEvent.click(s.findHeader().getElement()));
    await screen.findByText(/⟦pages⟧/);
    const reasons = createWrapper(container)
      .findAllButtons()
      .map((b) => b.getElement())
      .filter((b) => b.hasAttribute('aria-disabled') || b.disabled);
    reasons.forEach((b) => {
      fireEvent.mouseEnter(b);
      fireEvent.focus(b);
    });
    await waitFor(() => expect(document.body.textContent).toContain('⟦This unit already has its default price.⟧'));
    await waitFor(() => expect(document.body.textContent).toContain('⟦This unit is in the default price list, so it cannot be deleted'));
  });

  it('shows the cannotSaveValidation save error from the catalog when the JSON typed is invalid', async () => {
    const { container } = await setup();
    chooseView(container, '⟦JSON View⟧');
    fireEvent.change(await screen.findByTestId('raw-editor'), { target: { value: '{ "pricing": [' } });
    clickButtonByText(container, '⟦Save changes⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(alert.textContent).toContain('⟦Cannot save: Pricing contains validation errors⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the saveFailed error from the catalog when the save returns false', async () => {
    const { container } = await setup();
    clickButtonByText(container, '⟦Save changes⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    await waitFor(() => expect(alert.textContent).toContain('⟦Failed to save pricing. Please try again.⟧'));
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the errorDetail error from the catalog when the save throws', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = await setup({ updatePricing: vi.fn().mockRejectedValue(new Error('boom')) });
    clickButtonByText(container, '⟦Save changes⟧');
    await screen.findByText(/⟦Error: ⟧boom/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'boom'], attributes: ['aria-label'] })).toEqual(
      [],
    );
  });

  it('shows the restoreFailed error from the catalog when the restore returns false', async () => {
    const { container } = await setup();
    clickButtonByText(container, '⟦Restore default (All)⟧');
    clickButtonByText(visibleModal(), '⟦Restore Defaults⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    await waitFor(() => expect(alert.textContent).toContain('⟦Failed to restore default pricing. Please try again.⟧'));
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the errorDetail error from the catalog when the restore throws', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = await setup({ restoreDefaultPricing: vi.fn().mockRejectedValue(new Error('boom')) });
    clickButtonByText(container, '⟦Restore default (All)⟧');
    clickButtonByText(visibleModal(), '⟦Restore Defaults⟧');
    await screen.findByText(/⟦Error: ⟧boom/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'boom'], attributes: ['aria-label'] })).toEqual(
      [],
    );
  });

  it('shows the exportFailed error from the catalog when the download cannot be made', async () => {
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: () => {
        throw new Error('boom');
      },
    });
    const { container } = await setup();
    clickButtonByText(container, '⟦Export⟧');
    clickButtonByText(visibleModal(), '⟦Export⟧');
    await screen.findByText(/⟦Export failed: ⟧boom/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'boom'], attributes: ['aria-label'] })).toEqual(
      [],
    );
  });

  it('words the server error of a failed save in French, then in English', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container, setLocale } = await setup({
      updatePricing: vi.fn().mockRejectedValue(new Error('An unexpected server error occurred. Request ID: r-1')),
    });
    clickButtonByText(container, '⟦Save changes⟧');
    await screen.findByText(/⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(alert.textContent).toContain('⟦An unexpected server error occurred. Request ID: ⟧r-1');
    expect(textOutsideCatalog(alert, { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual([]);
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving pricing').textContent).toContain(
        'Error: An unexpected server error occurred. Request ID: r-1',
      ),
    );
  });

  it('words the server error of a failed restore in French, then in English', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container, setLocale } = await setup({
      restoreDefaultPricing: vi.fn().mockRejectedValue(new Error('An unexpected server error occurred. Request ID: r-1')),
    });
    clickButtonByText(container, '⟦Restore default (All)⟧');
    clickButtonByText(visibleModal(), '⟦Restore Defaults⟧');
    await screen.findByText(/⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual(
      [],
    );
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving pricing').textContent).toContain(
        'Error: An unexpected server error occurred. Request ID: r-1',
      ),
    );
  });

  it('words the server error of a failed export in French, then in English', async () => {
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: () => {
        throw new Error('An unexpected server error occurred. Request ID: r-1');
      },
    });
    const { container, setLocale } = await setup();
    clickButtonByText(container, '⟦Export⟧');
    clickButtonByText(visibleModal(), '⟦Export⟧');
    await screen.findByText(/⟦Export failed: ⟧⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual(
      [],
    );
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving pricing').textContent).toContain(
        'Export failed: An unexpected server error occurred. Request ID: r-1',
      ),
    );
  });
});
