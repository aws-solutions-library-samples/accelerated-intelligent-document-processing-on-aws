// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Configuration Profiles list offers Activate and Delete Selected only to the roles
 * the API admits for them, and an activation or delete the API refuses is shown on the
 * page, not only written to the console.
 *
 * The page, its real table and the real `useUserRole` are rendered for a user in each app
 * group; only the session, the API client and the profile list are stubbed. The expected
 * answer is read from scripts/api_rbac_expectations.yaml.
 */

import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, Route, Routes } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ALL_APP_GROUPS, groupsAdmittedByAll, sessionInGroups } from '../../../test-utils/rbac-expectations';
import { CONFIGURATION_ACTIONS } from './configuration-actions';

const state = vi.hoisted(() => ({
  fetchSharedAuthSession: vi.fn(),
  graphql: vi.fn(),
  fetchVersion: vi.fn(),
  setActiveVersion: vi.fn(),
  deleteVersion: vi.fn(),
  fetchVersions: vi.fn(),
}));

vi.mock('../../../api/auth-session', () => ({ fetchSharedAuthSession: (...args: unknown[]) => state.fetchSharedAuthSession(...args) }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...args: unknown[]) => state.graphql(...args) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'default', isActive: true, managed: true }, { versionName: 'plain' }],
    loading: false,
    loaded: true,
    error: null,
    fetchVersions: state.fetchVersions,
    fetchVersion: state.fetchVersion,
    setActiveVersion: state.setActiveVersion,
    deleteVersion: state.deleteVersion,
    saveAsNewVersion: vi.fn(),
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
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import { resetSharedProfileScope } from '../../../hooks/use-user-role';
import ConfigurationProfilesPage from '../ConfigurationProfilesPage';

/** What the dispatcher sends for a caller whose groups the operation does not admit. */
const REFUSED = { errors: [{ message: 'Unauthorized: requires one of [Admin]', errorType: 'Unauthorized' }] };

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderAs = async (groups: string[]) => {
  state.fetchSharedAuthSession.mockResolvedValue(sessionInGroups(groups));
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={['/documents/config']}>
        <Routes>
          <Route path="/documents/config" element={<ConfigurationProfilesPage />} />
          <Route path="/documents/config/:profile" element={null} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );
  await flush();
  await flush();
};

const table = () => createWrapper(document.body).findTable()!;
/** The table's header button whose label starts with `label`, or undefined. */
const headerButton = (label: string) =>
  table()
    .findHeaderSlot()!
    .findAllButtons()
    .find((b) => (b.getElement().textContent ?? '').trim().startsWith(label));

const selectRow = async (row: number) => {
  table().findRowSelectionArea(row)!.click();
  await flush();
};

beforeEach(() => {
  resetSharedProfileScope();
  state.fetchSharedAuthSession.mockReset();
  state.graphql
    .mockReset()
    .mockImplementation(({ query }: { query: unknown }) =>
      String(query).includes('getMyProfile')
        ? Promise.resolve({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } })
        : Promise.reject(new Error(`unexpected call: ${String(query).slice(0, 60)}`)),
    );
  state.fetchVersion.mockReset().mockResolvedValue({ schema: {}, default: JSON.stringify({ use_aws_blueprints: false }), custom: '' });
  state.setActiveVersion.mockReset().mockResolvedValue({});
  state.deleteVersion.mockReset().mockResolvedValue({});
  state.fetchVersions.mockReset().mockResolvedValue(undefined);
});

const BUTTONS = [
  ['Activate', 'activate'],
  ['Delete Selected', 'delete'],
] as const;

describe('the Configuration Profiles list offers each action to the roles the API admits', () => {
  describe.each(ALL_APP_GROUPS)('a user in the %s group', (group) => {
    it.each(BUTTONS)('is offered %s exactly when the server admits the group', async (label, action) => {
      await renderAs([group]);
      // The list itself renders for every group: a missing button is the gate, not an empty page.
      expect(headerButton('Compare profiles')).toBeDefined();
      const allowed = groupsAdmittedByAll(CONFIGURATION_ACTIONS[action].operations).includes(group);
      expect(headerButton(label) !== undefined).toBe(allowed);
    });
  });
});

describe('a refusal from the API is shown on the page', () => {
  it('shows a refused activation as an error, naming what was refused', async () => {
    state.setActiveVersion.mockRejectedValue(REFUSED);
    await renderAs(['Author']);
    await selectRow(2);
    headerButton('Activate')!.click();
    await flush();

    expect(state.setActiveVersion).toHaveBeenCalledWith('plain');
    const alert = createWrapper(document.body).findAlert()!;
    expect(alert.findHeader()!.getElement().textContent).toBe('Profile not activated');
    expect(alert.findContent().getElement().textContent).toBe(
      'You do not have permission to activate this configuration profile. If your account is new, ask an administrator to assign it a role.',
    );

    alert.findDismissButton()!.click();
    await flush();
    expect(screen.queryByText('Profile not activated')).not.toBeInTheDocument();
  });

  it('shows a failed activation with the server text when it is not a refusal', async () => {
    state.setActiveVersion.mockRejectedValue(new Error('Profile is being updated'));
    await renderAs(['Admin']);
    await selectRow(2);
    headerButton('Activate')!.click();
    await flush();

    expect(screen.getByText('Failed to activate this configuration profile: Profile is being updated')).toBeInTheDocument();
  });

  it('shows a refused delete as an error and reloads the list, which an earlier delete may have changed', async () => {
    state.deleteVersion.mockRejectedValue(REFUSED);
    await renderAs(['Admin']);
    await selectRow(2);
    headerButton('Delete Selected')!.click();
    await flush();
    // The confirmation dialog.
    const confirm = createWrapper(document.body)
      .findAllModals()
      .find((m) => m.isVisible())!;
    confirm
      .findFooter()!
      .findAllButtons()
      .find((b) => b.getElement().textContent === 'Delete')!
      .click();
    await flush();

    expect(state.deleteVersion).toHaveBeenCalledWith('plain', true);
    await waitFor(() => expect(screen.getByText('Profiles not deleted')).toBeInTheDocument());
    expect(
      screen.getByText(
        'You do not have permission to delete configuration profiles. If your account is new, ask an administrator to assign it a role.',
      ),
    ).toBeInTheDocument();
    expect(state.fetchVersions).toHaveBeenCalled();
  });

  it('shows a refused sync before a Blueprint-mode activation with the permission text, not "undefined"', async () => {
    state.fetchVersion.mockResolvedValue({ schema: {}, default: JSON.stringify({ use_aws_blueprints: true }), custom: '' });
    state.graphql.mockImplementation(({ query }: { query: unknown }) =>
      String(query).includes('getMyProfile')
        ? Promise.resolve({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } })
        : Promise.reject(REFUSED),
    );
    await renderAs(['Author']);
    await selectRow(2);
    headerButton('Activate')!.click();
    await flush();
    screen.getByRole('button', { name: 'Confirm Activate' }).click();
    await flush();
    await flush();

    expect(screen.getByText('Blueprint sync error')).toBeInTheDocument();
    expect(
      screen.getByText(
        "You do not have permission to sync this profile's blueprints. If your account is new, ask an administrator to assign it a role.",
      ),
    ).toBeInTheDocument();
  });
});
