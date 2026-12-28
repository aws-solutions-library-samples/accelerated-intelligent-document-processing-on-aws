// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Pricing page and its help panel under `fr-CA` with a marked catalog: every text the page,
 * its service sections, each dialog and the alerts show comes from the catalog, and a unit code
 * is shown through its label. The same renders under `en` read the English the page showed before.
 */

import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="raw-editor" /> }));

// Stable objects: the page re-syncs its views whenever the hook returns a new one.
const state = vi.hoisted(() => ({
  hook: {} as Record<string, unknown>,
  pricing: {
    pricing: [
      { name: 'bedrock/us.amazon.nova-pro-v1:0', units: [{ name: 'inputTokens', price: '0.003' }] },
      { name: 'textract/detect_document_text', units: [{ name: 'pages', price: '0.0015' }] },
      { name: 'zeta/api', units: [{ name: 'widgets', price: 'abc' }] },
    ],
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
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import PricingLayout from '../PricingLayout';
import ToolsPanel from '../tools-panel';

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
  // Fixture data shown as it is: service and model names, prices, and a unit code the label map does not know.
  'Amazon Bedrock',
  'Amazon Textract',
  'Zeta',
  'zeta/api',
  'us.amazon.nova-pro-v1:0',
  'detect_document_text',
  'widgets',
  '0.003',
  '0.0015',
  'abc',
  'YAML',
  'JSON',
  // Cloudscape's own French built-ins: the Alert type labels, the close and clear buttons, the expandable section hint.
  'Erreur',
  'Avertissement',
  'Informations',
  'Réussi',
  "Ignorer l'alerte",
  'Effacer',
];

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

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

describe('Pricing page, fr-CA', () => {
  it('shows the page, its sections, unit labels and alerts from the catalog', async () => {
    setHook();
    const { container } = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Pricing Configuration⟧/);
    createWrapper(container)
      .findAllExpandableSections()
      .forEach((s) => fireEvent.click(s.findHeader().getElement()));
    await screen.findByText(/⟦inputTokens⟧/);
    expect(container.textContent).toContain('⟦pages⟧');
    // A unit code the label map does not know shows as stored.
    expect(container.textContent).toContain('widgets');
    expect(container.textContent).not.toContain('⟦widgets⟧');
    // The zeta service's API name, as stored; allowed here only, where its row shows it.
    expect(textOutsideCatalog(container, { allowed: [...DATA, 'api'], attributes: ['aria-label'] })).toEqual([]);
  });

  it("names the units with PR 1's shared pricing unit labels, as the Estimated Cost table does", async () => {
    setHook();
    // Ruling (22): one set of unit keys for every screen, PR 1's common.pricingUnit.*.
    const shared = { ...markedCatalog(), 'common.pricingUnit.inputTokens': 'jetons d’entrée (shared)' };
    const { container } = renderWithIntl(<PricingLayout />, { ...fr, messages: shared });
    await screen.findByText(/⟦Pricing Configuration⟧/);
    createWrapper(container)
      .findAllExpandableSections()
      .forEach((s) => fireEvent.click(s.findHeader().getElement()));
    expect(await screen.findByText('jetons d’entrée (shared)')).toBeInTheDocument();
  });

  it('shows the Add, Restore and Export dialogs from the catalog', async () => {
    setHook();
    const { container } = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Pricing Configuration⟧/);

    clickButtonByText(container, '⟦Add Service/API⟧');
    const add = visibleModal();
    await waitFor(() => expect(add.textContent).toContain('⟦Add Service/API Pricing⟧'));
    expect(textOutsideCatalog(add, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    clickButtonByText(add, '⟦Cancel⟧');

    clickButtonByText(container, '⟦Restore default (All)⟧');
    const restore = visibleModal();
    await waitFor(() => expect(restore.textContent).toContain('⟦Restore All Pricing to Default⟧'));
    expect(textOutsideCatalog(restore, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    clickButtonByText(restore, '⟦Cancel⟧');

    clickButtonByText(container, '⟦Export⟧');
    const exp = visibleModal();
    await waitFor(() => expect(exp.textContent).toContain('⟦Export Pricing⟧'));
    // The default file name (docs/web-ui.md, What stays English: exported files' names), here only.
    expect(textOutsideCatalog(exp, { allowed: [...DATA, 'pricing'], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the loading, load-error and unavailable states from the catalog', async () => {
    setHook({ loading: true });
    const loading = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Loading pricing data\.\.\.⟧/);
    expect(textOutsideCatalog(loading.container)).toEqual([]);
    loading.unmount();

    setHook({ error: 'Failed to load pricing: boom' });
    const failed = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Error loading pricing⟧/);
    // The error text is the hook's own, formatted there (see the hook's test).
    expect(textOutsideCatalog(failed.container, { allowed: ['Failed to load pricing: boom', 'Erreur'] })).toEqual([]);
    failed.unmount();

    setHook({}, null);
    const missing = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Pricing not available⟧/);
    expect(textOutsideCatalog(missing.container, { allowed: ['Erreur'] })).toEqual([]);
  });

  it('shows the empty state from the catalog', async () => {
    setHook({}, { pricing: [] });
    const { container } = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦No pricing data configured⟧/);
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('keeps a save error as a message, so it follows a language switch', async () => {
    setHook();
    const { container, setLocale } = renderWithIntl(<PricingLayout />, fr);
    await screen.findByText(/⟦Save changes⟧/);
    clickButtonByText(container, '⟦Save changes⟧');
    // One price is invalid ("abc"): the plural is in the message.
    await screen.findByText(/⟦Cannot save: ⟧/);
    setLocale('en');
    await screen.findByText('Cannot save: 1 price is not valid. Correct the prices listed under Invalid prices and save again.');
  });

  it('shows the help panel from the catalog', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, fr);
    await screen.findByText(/⟦Cost Calculator⟧/);
    expect(textOutsideCatalog(container, { allowed: ['Informations'] })).toEqual([]);
  });
});

describe('Pricing page, en', () => {
  it('shows the unit codes as stored, and the section titles and column name as before', async () => {
    setHook();
    const { container } = render(
      <IntlProvider locale="en" defaultLocale="en">
        <PricingLayout />
      </IntlProvider>,
    );
    createWrapper(container)
      .findAllExpandableSections()
      .forEach((s) => fireEvent.click(s.findHeader().getElement()));
    expect(screen.getByText('Amazon Bedrock Pricing')).toBeTruthy();
    expect(screen.getByText('Zeta Pricing')).toBeTruthy();
    expect(screen.getByText('inputTokens')).toBeTruthy();
    expect(screen.getByText('pages')).toBeTruthy();
    expect(screen.getByText('widgets')).toBeTruthy();
    expect(screen.getAllByText('Service / API').length).toBeGreaterThan(0);
  });
});
