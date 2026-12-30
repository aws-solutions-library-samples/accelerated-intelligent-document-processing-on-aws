// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Configuration Profiles list under fr-CA: the text of a failed library listing that is not an `Error`
 * (an Amplify `{ errors }` rejection) is read through `getErrorMessage` and `describeServerText`, so a coded
 * text reads in French and the line never shows "undefined"; the warnings a created profile's save returned,
 * and the error of a blueprint sync run before an activation, are worded the same way.
 */

import { act } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  listConfigurations: vi.fn(),
  fetchVersion: vi.fn(),
  table: {} as Record<string, (...args: unknown[]) => unknown>,
  onCreated: null as null | ((name: string, warnings: string[]) => Promise<void>),
  setSuccessMessage: vi.fn(),
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'default', isActive: true }],
    loading: false,
    loaded: true,
    error: null,
    fetchVersions: vi.fn(),
    fetchVersion: state.fetchVersion,
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, allowedConfigVersions: null, loading: false }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({
  default: () => ({ listConfigurations: state.listConfigurations, getFile: vi.fn() }),
}));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: { IDPPattern: 'unified' } }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: state.setSuccessMessage }),
}));
vi.mock('../ConfigurationVersionsTable', () => ({
  default: (props: Record<string, (...args: unknown[]) => unknown>) => {
    state.table = props;
    return null;
  },
}));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({
  default: ({ onCreated }: { onCreated: (name: string, warnings: string[]) => Promise<void> }) => {
    state.onCreated = onCreated;
    return null;
  },
}));

import ConfigurationProfilesPage from '../ConfigurationProfilesPage';

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderPage = () =>
  renderWithIntl(
    <MemoryRouter initialEntries={['/documents/config']}>
      <Routes>
        <Route path="/documents/config" element={<ConfigurationProfilesPage />} />
        <Route path="/documents/config/:profile" element={null} />
      </Routes>
    </MemoryRouter>,
    { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
  );

beforeEach(() => {
  state.graphql.mockReset();
  state.listConfigurations.mockReset();
  state.fetchVersion.mockReset();
  state.setSuccessMessage.mockReset();
  state.onCreated = null;
});

describe('the Configuration Profiles list under fr-CA', () => {
  it('words a library listing refused with a coded text that is not an Error', async () => {
    state.listConfigurations.mockRejectedValue({ errors: [{ message: 'BAD_ARGUMENT: the folder is missing' }] });
    renderPage();
    await act(async () => {
      state.table.onImportAsNewVersion();
    });
    await flush();
    const fromLibrary = createWrapper(document.body)
      .findAllButtons()
      .find((b) => /library/i.test(b.getElement().textContent ?? ''))!;
    await act(async () => {
      fromLibrary.click();
    });
    await flush();

    const alert = createWrapper(document.body)
      .findAllAlerts()
      .find((a) => (a.getElement().textContent ?? '').includes('the folder is missing'))!;
    const text = alert.getElement().textContent ?? '';
    expect(text).not.toContain('undefined');
    expect(text).toContain('⟦BAD_ARGUMENT: ⟧the folder is missing');
  });

  it('words the warnings a created profile came with', async () => {
    renderPage();
    // The catalog arrives asynchronously: report again until the text is the catalog's.
    await vi.waitFor(async () => {
      await act(async () => {
        await state.onCreated!('my-copy', ['BAD_ARGUMENT: the rule is empty.', 'B.']);
      });
      expect(state.setSuccessMessage.mock.calls.at(-1)?.[0]).toContain('⟦');
    });
    expect(state.setSuccessMessage.mock.calls.at(-1)?.[0]).toContain('⟦BAD_ARGUMENT: ⟧the rule is empty. B.');
  });

  it.each([
    [
      'a refused sync with a coded text',
      { success: false, error: { message: 'BAD_ARGUMENT: the project is not linked' } },
      '⟦BAD_ARGUMENT: ⟧the project is not linked',
    ],
    [
      'a partly done sync with a coded text',
      { success: true, error: { type: 'PARTIAL_SYNC_ERROR', message: 'BAD_ARGUMENT: one class' } },
      '⟦BAD_ARGUMENT: ⟧one class',
    ],
  ])('shows %s in French before the activation', async (_name, answer, expected) => {
    state.fetchVersion.mockResolvedValue({ schema: {}, default: JSON.stringify({ use_aws_blueprints: true }), custom: '' });
    state.graphql.mockResolvedValue({ data: { syncBlueprints: answer } });
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });
    await flush();
    const modal = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    const buttons = modal.findFooter()!.findAllButtons();
    await act(async () => {
      buttons[buttons.length - 1].click();
    });
    await flush();
    await flush();

    const alerts = createWrapper(document.body)
      .findAllAlerts()
      .map((a) => a.getElement().textContent ?? '');
    expect(alerts.some((t) => t.includes(expected))).toBe(true);
  });
});
