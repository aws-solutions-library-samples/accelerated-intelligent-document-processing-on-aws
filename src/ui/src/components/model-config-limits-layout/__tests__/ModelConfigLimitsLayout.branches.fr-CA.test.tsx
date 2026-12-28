// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Model Limits page under `fr-CA` with a marked catalog, on the branches the other tests do not
 * reach: each "Cannot save" message, the save and restore failures with their error detail, the export
 * failure, the YAML conversion failure, the success and syncing alerts, the empty-table alert and the
 * heading a non-admin sees. Each text comes from the catalog.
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

// Stable objects: the page re-syncs its views whenever the hook returns a new one.
const state = vi.hoisted(() => ({
  hook: {} as Record<string, unknown>,
  isAdmin: true,
  limits: {
    model_limits: [{ pattern: 'claude-sonnet-4-5', max_output_tokens: 64000, max_input_tokens: 200000, description: 'Sonnet' }],
  },
  defaults: { model_limits: [{ pattern: 'nova-pro', max_output_tokens: 5000 }] },
  pricing: { pricing: [] },
}));
vi.mock('../../../hooks/use-model-config-limits', () => ({ default: () => state.hook }));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => ({ pricing: state.pricing }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: state.isAdmin, loading: false, sessionError: false, retrySession: vi.fn() }),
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

// Fixture data shown as it is, and Cloudscape's own French built-ins on the alerts and the page.
const DATA = [
  'claude-sonnet-4-5',
  'Sonnet',
  'nova-pro',
  'YAML',
  'JSON',
  'model_config_limits',
  'model_limits',
  '64000',
  '200000',
  '#',
  'us.anthropic.claude-sonnet-5',
  'Erreur',
  'Informations',
  'Réussi',
  "Ignorer l'alerte",
  'Effacer',
  'Avertissement',
  // Error texts the tests raise themselves.
  'boom',
  'abc',
  // Cloudscape's French name for the spinner in the syncing alert.
  'Chargement',
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  state.isAdmin = true;
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

const setup = async (overrides: Record<string, unknown> = {}, limits: unknown = state.limits) => {
  setHook(overrides, limits);
  const view = renderWithIntl(<ModelConfigLimitsLayout />, fr);
  await screen.findByText(/⟦Model Limits Configuration⟧|⟦View Model Limits⟧/);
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

/** Type `text` in the JSON editor. */
const typeJson = async (container: HTMLElement, text: string): Promise<void> => {
  chooseView(container, '⟦JSON View⟧');
  const editor = await screen.findByTestId('raw-editor');
  fireEvent.change(editor, { target: { value: text } });
};

const clickByText = (root: HTMLElement, text: string): void => {
  const found = createWrapper(root)
    .findAllButtons()
    .find((b) => b.getElement().textContent === text);
  if (!found) throw new Error(`no button ${text}`);
  fireEvent.click(found.getElement());
};

/** The alert of `root` whose text includes `text`. */
const alertWith = (root: HTMLElement, text: string): HTMLElement => {
  const found = createWrapper(root)
    .findAllAlerts()
    .find((a) => a.getElement().textContent?.includes(text));
  if (!found) throw new Error(`no alert with ${text}`);
  return found.getElement();
};

function visibleModal(): HTMLElement {
  const open = createWrapper(document.body)
    .findAllModals()
    .find((m) => m.isVisible());
  if (!open) throw new Error('no dialog is open');
  return open.getElement();
}

const SAVE_ERROR_HEADER = '⟦Error saving model limits⟧';

describe('Model Limits page branches, fr-CA', () => {
  it.each([
    ['cannotSaveNoList', '{}', '⟦Cannot save: expected a top-level "model_limits" list⟧'],
    [
      'cannotSaveMaxOutput',
      '{"model_limits":[{"pattern":"abc","max_output_tokens":0}]}',
      '⟦Cannot save: entry ⟧1⟦ ("⟧abc⟦") needs a positive integer max_output_tokens⟧',
    ],
    [
      'cannotSaveMaxInput',
      '{"model_limits":[{"pattern":"abc","max_output_tokens":1,"max_input_tokens":-5}]}',
      '⟦Cannot save: entry ⟧1⟦ ("⟧abc⟦") has an invalid max_input_tokens⟧',
    ],
  ])('shows the %s save error from the catalog', async (_id, json, message) => {
    const { container } = await setup();
    await typeJson(container, json);
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(alert.textContent).toContain(message);
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the cannotSaveValidation save error from the catalog when the JSON typed is invalid', async () => {
    const { container } = await setup();
    await typeJson(container, '{ "model_limits": [');
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(alert.textContent).toContain('⟦Cannot save: model limits contain validation errors⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the saveFailed error from the catalog when the save returns false', async () => {
    const { container } = await setup();
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    await waitFor(() => expect(alert.textContent).toContain('⟦Failed to save model limits. Please try again.⟧'));
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the errorDetail error from the catalog when the save throws', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = await setup({ updateModelConfigLimits: vi.fn().mockRejectedValue(new Error('boom')) });
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText(/⟦Error: ⟧boom/);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the restoreFailed error from the catalog when the restore returns false', async () => {
    const { container } = await setup();
    clickByText(container, '⟦Restore default (All)⟧');
    const restore = visibleModal();
    clickByText(restore, '⟦Restore Defaults⟧');
    await screen.findByText(SAVE_ERROR_HEADER);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    await waitFor(() => expect(alert.textContent).toContain('⟦Failed to restore default model limits. Please try again.⟧'));
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the errorDetail error from the catalog when the restore throws', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container } = await setup({ restoreDefaultModelConfigLimits: vi.fn().mockRejectedValue(new Error('boom')) });
    clickByText(container, '⟦Restore default (All)⟧');
    clickByText(visibleModal(), '⟦Restore Defaults⟧');
    await screen.findByText(/⟦Error: ⟧boom/);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the exportFailed error from the catalog when the download cannot be made', async () => {
    // jsdom has no object URLs: make the call fail the way a browser that refuses the blob would.
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: () => {
        throw new Error('boom');
      },
    });
    const { container } = await setup();
    clickByText(container, '⟦Export⟧');
    clickByText(visibleModal(), '⟦Export⟧');
    await screen.findByText(/⟦Export failed: ⟧boom/);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the yamlConvertFailed text from the catalog in the YAML view when the YAML cannot be written', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    vi.spyOn(yaml, 'dump').mockImplementation(() => {
      throw new Error('boom');
    });
    const { container, setLocale } = await setup();
    chooseView(container, '⟦YAML View⟧');
    const editor = (await screen.findByTestId('raw-editor')) as HTMLTextAreaElement;
    // The mount effect stores a marker, not text, and the view words it while it renders.
    expect(editor.value).toBe('⟦# Error converting to YAML⟧');
    setLocale('en');
    await waitFor(() => expect((screen.getByTestId('raw-editor') as HTMLTextAreaElement).value).toBe('# Error converting to YAML'));
  });

  it('shows the savedHeader and savedBody alert from the catalog when the save succeeds', async () => {
    const { container } = await setup({ updateModelConfigLimits: vi.fn().mockResolvedValue(true) });
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText('⟦Model limits saved successfully⟧');
    const alert = alertWith(container, '⟦Model limits saved successfully⟧');
    expect(alert.textContent).toContain('⟦Your model limit changes have been saved.');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the syncingHeader alert from the catalog while the limits refresh', async () => {
    const { container } = await setup({ refreshing: true });
    await screen.findByText('⟦Syncing model limits...⟧');
    const alert = alertWith(container, '⟦Syncing model limits...⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the noLimitsHeader alert from the catalog when there are no entries', async () => {
    const { container } = await setup({}, { model_limits: [] });
    await screen.findByText('⟦No model limits configured⟧');
    const alert = alertWith(container, '⟦No model limits configured⟧');
    expect(textOutsideCatalog(alert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the headingViewer heading from the catalog to a user who is not an admin', async () => {
    state.isAdmin = false;
    const { container } = await setup();
    await screen.findByText('⟦View Model Limits⟧');
    expect(container.textContent).not.toContain('⟦Model Limits Configuration⟧');
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('words the server error of a failed save in French, then in English', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const failing = vi.fn().mockRejectedValue(new Error('An unexpected server error occurred. Request ID: r-1'));
    const { container, setLocale } = await setup({ updateModelConfigLimits: failing });
    clickByText(container, '⟦Save changes⟧');
    await screen.findByText(/⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    const alert = alertWith(container, SAVE_ERROR_HEADER);
    expect(alert.textContent).toContain('⟦An unexpected server error occurred. Request ID: ⟧r-1');
    expect(textOutsideCatalog(alert, { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual([]);
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving model limits').textContent).toContain(
        'Error: An unexpected server error occurred. Request ID: r-1',
      ),
    );
  });

  it('words the server error of a failed restore in French, then in English', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const { container, setLocale } = await setup({
      restoreDefaultModelConfigLimits: vi.fn().mockRejectedValue(new Error('An unexpected server error occurred. Request ID: r-1')),
    });
    clickByText(container, '⟦Restore default (All)⟧');
    clickByText(visibleModal(), '⟦Restore Defaults⟧');
    await screen.findByText(/⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual(
      [],
    );
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving model limits').textContent).toContain(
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
    clickByText(container, '⟦Export⟧');
    clickByText(visibleModal(), '⟦Export⟧');
    await screen.findByText(/⟦Export failed: ⟧⟦An unexpected server error occurred. Request ID: ⟧r-1/);
    expect(textOutsideCatalog(alertWith(container, SAVE_ERROR_HEADER), { allowed: [...DATA, 'r-1'], attributes: ['aria-label'] })).toEqual(
      [],
    );
    setLocale('en');
    await waitFor(() =>
      expect(alertWith(container, 'Error saving model limits').textContent).toContain(
        'Export failed: An unexpected server error occurred. Request ID: r-1',
      ),
    );
  });
});
