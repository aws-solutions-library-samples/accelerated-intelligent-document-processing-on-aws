// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Model Limits page under `fr-CA` with a marked catalog: every text the page, each dialog,
 * the model-ID tester and the error alerts show comes from the catalog. The same renders under
 * `en` read the English the page showed before its text became messages.
 */

import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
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
  limits: {
    model_limits: [
      { pattern: 'claude-sonnet-4-5', max_output_tokens: 64000, max_input_tokens: 200000, description: 'Sonnet' },
      { pattern: '', max_output_tokens: 4096 },
    ],
  },
  defaults: { model_limits: [{ pattern: 'nova-pro', max_output_tokens: 5000 }] },
  pricing: { pricing: [{ name: 'bedrock/us.amazon.nova-pro-v1:0', units: [] }] },
}));
vi.mock('../../../hooks/use-model-config-limits', () => ({ default: () => state.hook }));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => ({ pricing: state.pricing }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import ModelConfigLimitsLayout from '../ModelConfigLimitsLayout';

const setHook = (overrides: Record<string, unknown> = {}, limits: unknown = state.limits): void => {
  state.hook = {
    modelConfigLimits: limits,
    defaultModelConfigLimits: state.defaults,
    loading: false,
    refreshing: false,
    error: null,
    fetchModelConfigLimits: vi.fn(),
    updateModelConfigLimits: vi.fn().mockResolvedValue(false),
    restoreDefaultModelConfigLimits: vi.fn().mockResolvedValue(false),
    ...overrides,
  };
};

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

// Fixture data the page shows as it is: the model patterns, the descriptions and the YAML and JSON names; then the items below.
const DATA = [
  'claude-sonnet-4-5',
  'Sonnet',
  'nova-pro',
  'YAML',
  'JSON',
  'model_config_limits',
  '64000',
  '200000',
  '#',
  // The example model ID in the tester's placeholder: a technical identifier.
  'us.anthropic.claude-sonnet-5',
  // Cloudscape's own French built-ins on an Alert: its type label and its dismiss button.
  'Erreur',
  "Ignorer l'alerte",
  // Cloudscape's French name for a dialog's close button.
  // Cloudscape's French names for the input's clear button and the success alert's type.
  'Effacer',
  'Réussi',
];

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

const button = (name: RegExp): HTMLElement => screen.getByRole('button', { name });

describe('Model Limits page, fr-CA', () => {
  it('shows the page, its table and the Add, Restore and Export dialogs from the catalog', async () => {
    setHook();
    const { container } = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Model Limits Configuration⟧/);
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);

    fireEvent.click(button(/⟦Add Pattern⟧/));
    const add = visibleModal();
    await within(add, /⟦Add Model Pattern⟧/);
    expect(textOutsideCatalog(add, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within_button(add, /⟦Cancel⟧/));

    fireEvent.click(button(/⟦Restore default \(All\)⟧/));
    const restore = visibleModal();
    await within(restore, /⟦Restore Model Limits to Default⟧/);
    expect(textOutsideCatalog(restore, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within_button(restore, /⟦Cancel⟧/));

    fireEvent.click(
      createWrapper(container)
        .findAllButtons()
        .find((b) => b.getElement().textContent === '⟦Export⟧')!
        .getElement(),
    );
    const exp = visibleModal();
    await within(exp, /⟦Export Model Limits⟧/);
    expect(textOutsideCatalog(exp, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the model-ID tester, a match and a miss from the catalog', async () => {
    setHook();
    const { container } = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Test a model ID⟧/);
    fireEvent.click(screen.getByText(/⟦Test a model ID⟧/));
    const section = createWrapper(container).findExpandableSection()!;
    const suggest = createWrapper(container).findAutosuggest()!;
    act(() => suggest.setInputValue('claude-sonnet-4-5-x'));
    // The entry number and the token counts are anchored where they end: "#1" must not be the start of "#10",
    // nor "200000" the start of "2000000".
    await screen.findByText(/⟦Matched entry #⟧1(?!\d)/);
    expect(textOutsideCatalog(section.getElement(), { allowed: [...DATA, 'claude-sonnet-4-5-x'], attributes: ['aria-label'] })).toEqual([]);
    expect(section.getElement().textContent).toMatch(/⟦Max output tokens: ⟧64000 {2}· {2}⟦Max input tokens: ⟧200000(?!\d)/);

    act(() => suggest.setInputValue('zzz'));
    await screen.findByText(/⟦No matching pattern⟧/);
    expect(
      textOutsideCatalog(section.getElement(), {
        allowed: [...DATA, 'zzz', 'Informations' /* Cloudscape's French type label of an info Alert */],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
  });

  it('shows the loading, load-error and unavailable states from the catalog', async () => {
    setHook({ loading: true });
    const loading = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Loading model limits\.\.\.⟧/);
    expect(textOutsideCatalog(loading.container)).toEqual([]);
    loading.unmount();

    setHook({ error: 'Failed to load model config limits: boom' });
    const failed = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Error loading model limits⟧/);
    // The error text comes from the hook, which formats it (see the hook's own test).
    expect(textOutsideCatalog(failed.container, { allowed: ['Failed to load model config limits: boom'] })).toEqual([]);
    failed.unmount();

    setHook({}, null);
    const missing = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Model limits not available⟧/);
    expect(textOutsideCatalog(missing.container)).toEqual([]);
  });

  it('keeps a save error as a message, so it follows a language switch', async () => {
    setHook();
    const { container, setLocale } = renderWithIntl(<ModelConfigLimitsLayout />, fr);
    await screen.findByText(/⟦Save changes⟧/);
    fireEvent.click(button(/⟦Save changes⟧/));
    await screen.findByText(/⟦Cannot save: entry ⟧2⟦ has an empty pattern⟧/);
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);

    setLocale('en');
    await screen.findByText('Cannot save: entry 2 has an empty pattern');
    expect(screen.getByText('Error saving model limits')).toBeTruthy();
  });

  it('shows the invalid-pattern count as a plural in English and in French', async () => {
    const entries = (n: number) => ({
      model_limits: Array.from({ length: n }, (_, i) => ({ pattern: `(${i}`, max_output_tokens: 1 })),
    });
    const probe = async (n: number, options: Parameters<typeof renderWithIntl>[1]) => {
      setHook({}, entries(n));
      const view = renderWithIntl(<ModelConfigLimitsLayout />, options);
      await screen.findByText(/Test a model ID/);
      fireEvent.click(screen.getByText(/Test a model ID/));
      const suggest = createWrapper(view.container).findAutosuggest()!;
      act(() => suggest.setInputValue('anything'));
      return view;
    };

    // English: today's text, 0 shows nothing, 1 says entry, 2 says entries.
    const zero = await probe(0, { locale: 'en' });
    await screen.findByText(/No matching pattern/);
    expect(zero.container.textContent).not.toContain('Skipped');
    zero.unmount();
    const one = await probe(1, { locale: 'en' });
    await screen.findByText('Skipped 1 entry with an invalid regex (row 1) — fix it before saving.');
    one.unmount();
    const two = await probe(2, { locale: 'en' });
    await screen.findByText('Skipped 2 entries with an invalid regex (rows 1, 2) — fix them before saving.');
    two.unmount();

    // French: a fixture message, where 0 and 1 take `one`.
    const messages = {
      ...markedCatalog(),
      'modelConfigLimits.layout.skippedInvalid':
        '{count, plural, one {# entrée ignorée (ligne {rows})} other {# entrées ignorées (lignes {rows})}}',
    };
    const frOptions = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages } as const;
    const frOne = await probe(1, frOptions);
    await screen.findByText('1 entrée ignorée (ligne 1)');
    frOne.unmount();
    await probe(2, frOptions);
    await screen.findByText('2 entrées ignorées (lignes 1, 2)');
  });
});

describe('Model Limits page, en', () => {
  it('reads the title, the test field and the Add Model Pattern dialog as before', async () => {
    setHook();
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <ModelConfigLimitsLayout />
      </IntlProvider>,
    );
    expect(screen.getByText('Model Limits Configuration')).toBeTruthy();
    expect(screen.getByText('Test a model ID')).toBeTruthy();
    fireEvent.click(button(/^Add Pattern$/));
    await waitFor(() => expect(screen.getByText('Add Model Pattern')).toBeTruthy());
    expect(screen.getByPlaceholderText('Claude Sonnet 4.5')).toBeTruthy();
  });
});

/** The dialog that is open: the page keeps every dialog in the DOM, closed. */
function visibleModal(): HTMLElement {
  const open = createWrapper(document.body)
    .findAllModals()
    .find((m) => m.isVisible());
  if (!open) throw new Error('no dialog is open');
  return open.getElement();
}

/** Wait for `text` inside `root`. */
async function within(root: HTMLElement, text: RegExp): Promise<void> {
  await waitFor(() => expect(root.textContent).toMatch(text));
}

/** The button of `root` whose text matches `name`. */
function within_button(root: HTMLElement, name: RegExp): HTMLElement {
  const found = Array.from(root.querySelectorAll('button')).find((b) => name.test(b.textContent ?? ''));
  if (!found) throw new Error(`no button ${String(name)}`);
  return found;
}
