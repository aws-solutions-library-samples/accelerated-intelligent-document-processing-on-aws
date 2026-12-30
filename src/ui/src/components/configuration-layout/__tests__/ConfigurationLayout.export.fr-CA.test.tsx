// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Export Configuration dialog under `fr-CA` with a marked catalog: its title, fields, format
 * choices' label, file name field and buttons come from the catalog. The profile name (the file
 * name it starts from) and the format names JSON and YAML stay as they are.
 */
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { MemoryRouter, Route, Routes } from 'react-router';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  tabs: [] as string[],
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
// Like the library, the stub shows its `loading` prop (default 'Loading...') in place of the editor.
vi.mock('@monaco-editor/react', () => ({
  default: ({ loading = 'Loading...' }: { loading?: string }) => <div data-testid="editor">{loading}</div>,
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'default', isActive: true }],
    loaded: true,
    loading: false,
    error: null,
    fetchVersions: vi.fn(),
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
    getVersionOptions: () => [],
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, allowedConfigVersions: null, loading: false }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }) }));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: {} }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));
vi.mock('../ConfigBuilder', () => ({
  default: ({ activeTabId }: { activeTabId: string }) => {
    state.tabs.push(activeTabId);
    return null;
  },
}));
vi.mock('../PromptPreview', () => ({
  default: ({ formValues }: { formValues: Record<string, unknown> }) => (
    <div data-testid="prompt-preview">{String(formValues.profile)}</div>
  ),
}));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import ConfigurationLayout from '../ConfigurationLayout';

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

beforeEach(() => {
  state.tabs = [];
  state.graphql.mockReset().mockResolvedValue({
    data: {
      getConfigVersion: {
        success: true,
        Schema: JSON.stringify({ type: 'object', properties: {} }),
        Default: JSON.stringify({ profile: 'default-values' }),
        Custom: JSON.stringify({}),
      },
    },
  });
});

afterEach(() => {
  window.location.hash = '';
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FIXTURE_DATA = [
  // The open profile's name, which the file name starts from, and the two format names.
  'default',
  'JSON',
  'YAML',
  // Cloudscape's own French built-in: the dialog's close button.
  'Fermer le modal',
];

describe('the Export Configuration dialog under fr-CA', () => {
  it('shows only catalog text', async () => {
    window.location.hash = '#/documents/config/default';
    renderWithIntl(
      <MemoryRouter initialEntries={['/documents/config/default']}>
        <Routes>
          <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
        </Routes>
      </MemoryRouter>,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    await settle();
    await settle();
    await screen.findAllByText(/⟦/);
    const menus = createWrapper(document.body).findAllButtonDropdowns();
    const menu = menus.find((m) => {
      m.openDropdown();
      const has = m.findItemById('export') !== null;
      if (!has) m.openDropdown();
      return has;
    })!;
    act(() => menu.findItemById('export')!.click());
    const dialog = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    expect(dialog.findHeader().getElement().textContent).toMatch(/⟦/);
    expect(textOutsideCatalog(dialog.getElement(), { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('the JSON and YAML views under fr-CA', () => {
  it.each(['json', 'yaml'])('shows the editor loading text of the %s view from the catalog', async (mode) => {
    window.location.hash = '#/documents/config/default';
    renderWithIntl(
      <MemoryRouter initialEntries={['/documents/config/default']}>
        <Routes>
          <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
        </Routes>
      </MemoryRouter>,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    await settle();
    await settle();
    await screen.findAllByText(/⟦/);
    const menu = createWrapper(document.body)
      .findAllButtonDropdowns()
      .find((m) => {
        m.openDropdown();
        const has = m.findItemById(mode) !== null;
        if (!has) m.openDropdown();
        return has;
      })!;
    act(() => menu.findItemById(mode)!.click());
    await settle();
    expect(screen.getByTestId('editor').textContent).toBe('⟦Loading...⟧');
  });
});
