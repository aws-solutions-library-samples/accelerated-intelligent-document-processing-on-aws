// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Model Limits page under `fr-CA` with a marked catalog, in its JSON and YAML views and on
 * Import: the validation alert of invalid JSON and invalid YAML typed in the editor, and the
 * import error alert of a bad file, come from the catalog. The parser's own detail is allowed.
 */

import React from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, screen } from '@testing-library/react';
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
  limits: { model_limits: [{ pattern: 'claude-sonnet-4-5', max_output_tokens: 64000 }] },
  defaults: { model_limits: [{ pattern: 'nova-pro', max_output_tokens: 5000 }] },
  pricing: { pricing: [] },
}));
vi.mock('../../../hooks/use-model-config-limits', () => ({ default: () => state.hook }));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => ({ pricing: state.pricing }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import ModelConfigLimitsLayout from '../ModelConfigLimitsLayout';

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

const BAD_JSON = '{ "model_limits": [';
const BAD_YAML = 'model_limits: [unclosed';

// Fixture data and Cloudscape's own French built-ins on the alerts and the page.
const DATA = [
  'claude-sonnet-4-5',
  'nova-pro',
  'YAML',
  'JSON',
  'model_config_limits',
  '64000',
  '#',
  'us.anthropic.claude-sonnet-5',
  'Avertissement',
  'Erreur',
  "Ignorer l'alerte",
];

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

const setup = async () => {
  state.hook = {
    modelConfigLimits: state.limits,
    defaultModelConfigLimits: state.defaults,
    loading: false,
    refreshing: false,
    error: null,
    fetchModelConfigLimits: vi.fn(),
    updateModelConfigLimits: vi.fn().mockResolvedValue(false),
    restoreDefaultModelConfigLimits: vi.fn().mockResolvedValue(false),
  };
  const view = renderWithIntl(<ModelConfigLimitsLayout />, fr);
  await screen.findByText(/⟦Model Limits Configuration⟧/);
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

const alertWith = (container: HTMLElement, header: string): HTMLElement => {
  const found = createWrapper(container)
    .findAllAlerts()
    .find((a) => a.getElement().textContent?.includes(header));
  if (!found) throw new Error(`no alert ${header}`);
  return found.getElement();
};

describe('Model Limits page views and import, fr-CA', () => {
  it.each([
    ['JSON', '⟦JSON View⟧', BAD_JSON, jsonDetail(BAD_JSON), '⟦Invalid JSON: ⟧'],
    ['YAML', '⟦YAML View⟧', BAD_YAML, yamlDetail(BAD_YAML), '⟦Invalid YAML: ⟧'],
  ])('shows the %s view and its invalid text alert from the catalog', async (_name, view, text, detail, message) => {
    const { container } = await setup();
    chooseView(container, view);
    const editor = await screen.findByTestId('raw-editor');
    fireEvent.change(editor, { target: { value: text } });

    await screen.findByText(/⟦Validation errors⟧/);
    const alert = createWrapper(container)
      .findAllAlerts()
      .find((a) => a.getElement().textContent?.includes('⟦Validation errors⟧'))!;
    expect(alert.getElement().textContent).toContain(message);
    expect(textOutsideCatalog(alert.getElement(), { allowed: [...DATA, detail], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the import error alert of a file that is not JSON from the catalog', async () => {
    const { container } = await setup();
    const input = document.getElementById('import-model-limits-file') as HTMLInputElement;
    const file = new File([BAD_JSON], 'limits.json', { type: 'application/json' });
    fireEvent.change(input, { target: { files: [file] } });

    await screen.findByText(/⟦Import error⟧/);
    const alert = createWrapper(container)
      .findAllAlerts()
      .find((a) => a.getElement().textContent?.includes('⟦Import error⟧'))!;
    expect(alert.getElement().textContent).toContain('⟦Import failed: ⟧');
    expect(textOutsideCatalog(alert.getElement(), { allowed: [...DATA, jsonDetail(BAD_JSON)], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows the import error alert of a file without a model_limits list from the catalog', async () => {
    const { container } = await setup();
    const input = document.getElementById('import-model-limits-file') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(['{"other": 1}'], 'limits.json')] } });

    await screen.findByText(/⟦Import error⟧/);
    const alert = createWrapper(container)
      .findAllAlerts()
      .find((a) => a.getElement().textContent?.includes('⟦Import error⟧'))!;
    expect(alert.getElement().textContent).toMatch(/⟦Invalid file format/);
    expect(textOutsideCatalog(alert.getElement(), { allowed: [...DATA, 'model_limits'], attributes: ['aria-label'] })).toEqual([]);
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

    const input = document.getElementById('import-model-limits-file') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File([BAD_JSON], 'limits.json')] } });
    await screen.findByText(/⟦Import error⟧/);
    const importAlert = alertWith(container, '⟦Import error⟧');
    expect(importAlert.textContent).not.toContain(jsonDetail(BAD_JSON));
    expect(importAlert.textContent).toMatch(/⟦Import failed: ⟧⟦[^⟧]+⟧/);
    expect(textOutsideCatalog(importAlert, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});
