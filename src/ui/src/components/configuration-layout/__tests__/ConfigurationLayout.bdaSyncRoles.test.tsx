// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * On a BDA profile's page, Sync from BDA and Sync to BDA are offered only to the roles the
 * API admits for syncBdaIdp, and a sync the API refuses is shown with words the user can
 * act on. The page and the real `useUserRole` are rendered for a user in each app group;
 * the expected answer is read from scripts/api_rbac_expectations.yaml.
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { ALL_APP_GROUPS, groupsAdmittedByAll, sessionInGroups } from '../../../test-utils/rbac-expectations';
import { CONFIGURATION_ACTIONS } from './configuration-actions';

const state = vi.hoisted(() => ({
  fetchSharedAuthSession: vi.fn(),
  graphql: vi.fn(),
  syncBdaIdp: vi.fn(),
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

const REFUSED = { errors: [{ message: 'Unauthorized: requires one of [Admin, Author]', errorType: 'Unauthorized' }] };

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderAs = async (groups: string[]): Promise<void> => {
  state.fetchSharedAuthSession.mockResolvedValue(sessionInGroups(groups));
  renderWithIntl(
    <MemoryRouter initialEntries={['/documents/config/bda']}>
      <Routes>
        <Route path="/documents/config/:profile" element={<ConfigurationLayout />} />
      </Routes>
    </MemoryRouter>,
  );
  await settle();
  await settle();
};

const actionsMenu = () =>
  createWrapper(document.body)
    .findAllButtonDropdowns()
    .find((d) => (d.findNativeButton().getElement().textContent ?? '').includes('Actions'))!;

/** The ids of the Actions menu's items. */
const menuItemIds = (): string[] => {
  const menu = actionsMenu();
  menu.openDropdown();
  return menu.findItems().map((item) => item.getElement().getAttribute('data-testid') ?? '');
};

beforeEach(() => {
  resetSharedProfileScope();
  state.fetchSharedAuthSession.mockReset();
  state.syncBdaIdp.mockReset();
  state.graphql.mockReset().mockImplementation(({ query }: { query: unknown }) => {
    const q = String(query);
    if (q.includes('getMyProfile')) return Promise.resolve({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } });
    if (q.includes('syncBdaIdp')) return state.syncBdaIdp();
    return Promise.resolve({
      data: {
        getConfigVersion: {
          success: true,
          Schema: JSON.stringify({ type: 'object', properties: {} }),
          Default: JSON.stringify({ use_bda: true, classes: [] }),
          Custom: JSON.stringify({}),
        },
      },
    });
  });
});

describe('Sync from BDA and Sync to BDA on a BDA profile', () => {
  describe.each(ALL_APP_GROUPS)('a user in the %s group', (group) => {
    it('is offered both exactly when the server admits the group for syncBdaIdp', async () => {
      await renderAs([group]);
      const ids = menuItemIds();
      // The menu renders for every group: Export is always there, so a missing sync item is the gate.
      expect(ids).toContain('export');
      const allowed = groupsAdmittedByAll(CONFIGURATION_ACTIONS['bda-sync'].operations).includes(group);
      expect(ids.includes('sync-from-bda')).toBe(allowed);
      expect(ids.includes('sync-to-bda')).toBe(allowed);
    });
  });

  it('shows a refused sync with the permission text, not "Sync failed: undefined"', async () => {
    state.syncBdaIdp.mockRejectedValue(REFUSED);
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
    await settle();

    expect(state.syncBdaIdp).toHaveBeenCalled();
    expect(screen.getByText('BDA/IDP sync error')).toBeInTheDocument();
    expect(
      screen.getByText(
        'You do not have permission to sync this profile with BDA. If your account is new, ask an administrator to assign it a role.',
      ),
    ).toBeInTheDocument();
  });
});
