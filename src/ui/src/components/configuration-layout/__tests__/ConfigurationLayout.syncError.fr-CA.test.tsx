// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A blueprint sync the server refuses, under fr-CA: the server's code reads in French, in the alert that
 * stays on the page, and a language switch rewords it with no further request.
 * (Setup as in ConfigurationLayout.bdaSyncRoles.test.tsx.)
 *
 * On a Blueprint-mode profile's page, Sync blueprints from project and Sync blueprints to
 * project are offered only to the roles the API admits for syncBlueprints, and a sync the
 * API refuses is shown with words the user can act on. The banner names the linked
 * project and the Blueprint service the profile selects. The page and the real `useUserRole` are rendered for a user in each app group;
 * the expected answer is read from scripts/api_rbac_expectations.yaml.
 */
import React from 'react';
import { act } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { I18n } from 'aws-amplify/utils';
import { markedCatalog } from '../../../test-utils/markedCatalog';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { sessionInGroups } from '../../../test-utils/rbac-expectations';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const state = vi.hoisted(() => ({
  fetchSharedAuthSession: vi.fn(),
  graphql: vi.fn(),
  syncBlueprints: vi.fn(),
  config: {} as Record<string, unknown>,
}));

vi.mock('../../../api/auth-session', () => ({ fetchSharedAuthSession: (...args: unknown[]) => state.fetchSharedAuthSession(...args) }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...args: unknown[]) => state.graphql(...args) }) }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'bda', isActive: true, bdaProjectArn: 'arn:aws:bedrock:us-east-1:000000000000:data-automation-project/x' }],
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
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }) }));
vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: {} }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));
vi.mock('../ConfigBuilder', () => ({ default: () => null }));
vi.mock('../PromptPreview', () => ({ default: () => null }));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import { resetSharedProfileScope } from '../../../hooks/use-user-role';
import ConfigurationLayout from '../ConfigurationLayout';

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderAs = async (groups: string[]) => {
  state.fetchSharedAuthSession.mockResolvedValue(sessionInGroups(groups));
  const view = renderWithIntl(
    <MemoryRouter initialEntries={['/documents/config/bda']}>
      <Routes>
        <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
      </Routes>
    </MemoryRouter>,
    { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
  );
  await settle();
  await settle();
  return view;
};

const actionsMenu = () =>
  createWrapper(document.body)
    .findAllButtonDropdowns()
    .find((d) => (d.findNativeButton().getElement().textContent ?? '').includes('Actions'))!;

beforeEach(() => {
  resetSharedProfileScope();
  state.fetchSharedAuthSession.mockReset();
  state.syncBlueprints.mockReset();
  state.config = { use_aws_blueprints: true, classes: [] };
  state.graphql.mockReset().mockImplementation(({ query }: { query: unknown }) => {
    const q = String(query);
    if (q.includes('getMyProfile')) return Promise.resolve({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } });
    // The UI sends the operation by its current name only.
    if (q.includes('syncBdaIdp')) throw new Error('the UI sent syncBdaIdp');
    if (q.includes('syncBlueprints')) return state.syncBlueprints();
    return Promise.resolve({
      data: {
        getConfigVersion: {
          success: true,
          Schema: JSON.stringify({ type: 'object', properties: {} }),
          Default: JSON.stringify(state.config),
          Custom: JSON.stringify({}),
        },
      },
    });
  });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const CODED = 'BAD_ARGUMENT: the project is not linked';

describe('a refused blueprint sync under fr-CA', () => {
  it('words the server code in French, and a switch to English shows it as sent without a request', async () => {
    state.syncBlueprints.mockRejectedValue({ errors: [{ message: CODED }] });
    const view = await renderAs(['Author']);
    const menu = actionsMenu();
    menu.openDropdown();
    menu.findItemById('sync-to-bda')!.click();
    await settle();
    const dialog = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    const buttons = dialog.findFooter()!.findAllButtons();
    buttons[buttons.length - 1].click();
    await settle();
    await settle();

    expect(state.syncBlueprints).toHaveBeenCalledTimes(1);
    const alert = () =>
      createWrapper(document.body)
        .findAllAlerts()
        .find((a) => (a.getElement().textContent ?? '').includes('project is not linked'))!;
    expect(alert().getElement().textContent).toContain('⟦');
    expect(alert().getElement().textContent).not.toContain(CODED);

    view.setLocale('en');
    await vi.waitFor(() => expect(alert().getElement().textContent).not.toContain('⟦'));
    expect(alert().getElement().textContent).toContain(CODED);
    expect(state.syncBlueprints).toHaveBeenCalledTimes(1);
  });

  it('shows the error of a partly done sync, a coded text, in French', async () => {
    state.syncBlueprints.mockResolvedValue({
      data: { syncBlueprints: { success: true, message: 'Synced', error: { type: 'PARTIAL_SYNC_ERROR', message: CODED } } },
    });
    await renderAs(['Author']);
    const menu = actionsMenu();
    menu.openDropdown();
    menu.findItemById('sync-to-bda')!.click();
    await settle();
    const dialog = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    const buttons = dialog.findFooter()!.findAllButtons();
    buttons[buttons.length - 1].click();
    await settle();
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 200));
    });

    const alert = createWrapper(document.body)
      .findAllAlerts()
      .find((a) => (a.getElement().textContent ?? '').includes('project is not linked'))!;
    const text = alert.getElement().textContent ?? '';
    expect(text).toContain('⟦');
    expect(text).not.toContain(CODED);
  });
});
