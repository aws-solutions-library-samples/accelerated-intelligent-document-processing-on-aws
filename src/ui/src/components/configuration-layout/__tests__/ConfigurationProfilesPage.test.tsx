// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Configuration Profiles list is where a profile is activated. A profile in Blueprint
 * mode is synced to its blueprint project first, after the user confirms in the shared
 * blueprint sync dialog; any other
 * profile is activated at once. Opening or creating a profile goes to its own page.
 */

import React from 'react';
import { act, render, screen, fireEvent } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  fetchVersion: vi.fn(),
  setActiveVersion: vi.fn(),
  fetchVersions: vi.fn(),
  table: {} as Record<string, (...args: unknown[]) => unknown>,
  onCreated: null as null | ((name: string, warnings: string[]) => Promise<void>),
  setSuccessMessage: vi.fn(),
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: [{ versionName: 'default', isActive: true }, { versionName: 'bda-profile' }, { versionName: 'plain' }],
    loading: false,
    loaded: true,
    error: null,
    fetchVersions: state.fetchVersions,
    fetchVersion: state.fetchVersion,
    setActiveVersion: state.setActiveVersion,
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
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

const seen = { path: '' };
const Where = () => {
  const location = useLocation();
  seen.path = location.pathname;
  return null;
};

const renderPage = () =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={['/documents/config']}>
        <Routes>
          <Route path="/documents/config" element={<ConfigurationProfilesPage />} />
          <Route path="/documents/config/:profile" element={null} />
        </Routes>
        <Where />
      </MemoryRouter>
    </IntlProvider>,
  );

const raw = (useBlueprints: boolean, extra: Record<string, unknown> = {}) => ({
  schema: {},
  default: JSON.stringify({ use_aws_blueprints: useBlueprints, ...extra }),
  custom: '',
});
/** A configuration from an older stack's API, which names the flag `use_bda`. */
const rawLegacy = (useBda: boolean) => ({ schema: {}, default: JSON.stringify({ use_bda: useBda }), custom: '' });

/** The dialogs open now (Cloudscape keeps a closed dialog in the document, hidden). */
const openDialogs = () =>
  createWrapper(document.body)
    .findAllModals()
    .filter((modal) => modal.isVisible());
const openDialog = (header: string) => openDialogs().find((modal) => modal.findHeader().getElement().textContent === header);

const flush = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

beforeEach(() => {
  state.graphql.mockReset();
  state.fetchVersion.mockReset();
  state.setActiveVersion.mockReset().mockResolvedValue({});
  state.fetchVersions.mockReset();
  state.onCreated = null;
  seen.path = '';
});

describe('activating a profile on the Configuration Profiles list', () => {
  it('activates a profile that is not in Blueprint mode at once, with no dialog', async () => {
    state.fetchVersion.mockResolvedValue(raw(false));
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('plain');
    });

    expect(state.setActiveVersion).toHaveBeenCalledWith('plain');
    expect(openDialog('Confirm Activate Profile')).toBeUndefined();
    expect(state.graphql).not.toHaveBeenCalled();
  });

  it('asks to confirm a Blueprint-mode profile, then syncs it and activates it', async () => {
    state.fetchVersion.mockResolvedValue(raw(true));
    state.graphql.mockResolvedValue({ data: { syncBlueprints: { success: true, message: 'ok' } } });
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });

    expect(openDialog('Confirm Activate Profile')).toBeDefined();
    expect(state.setActiveVersion).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Confirm Activate' }));
    await flush();

    expect(state.graphql).toHaveBeenCalledTimes(1);
    expect(String(state.graphql.mock.calls[0][0].query)).toContain('syncBlueprints(');
    expect(String(state.graphql.mock.calls[0][0].query)).not.toContain('syncBdaIdp');
    expect(state.graphql.mock.calls[0][0].variables).toEqual({
      versionName: 'bda-profile',
      direction: 'idp_to_bda',
      syncMode: 'replace',
      saveArn: true,
    });
    expect(state.setActiveVersion).toHaveBeenCalledWith('bda-profile');
    expect(screen.queryByText('Blueprint sync error')).not.toBeInTheDocument();
  });

  it('asks to confirm a profile whose older configuration names the flag use_bda', async () => {
    state.fetchVersion.mockResolvedValue(rawLegacy(true));
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });

    expect(openDialog('Confirm Activate Profile')).toBeDefined();
    expect(state.setActiveVersion).not.toHaveBeenCalled();
  });

  it('activates at once when use_aws_blueprints is off, whatever an earlier use_bda says', async () => {
    state.fetchVersion.mockResolvedValue({ schema: {}, default: JSON.stringify({ use_aws_blueprints: false, use_bda: true }), custom: '' });
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('plain');
    });

    expect(openDialog('Confirm Activate Profile')).toBeUndefined();
    expect(state.setActiveVersion).toHaveBeenCalledWith('plain');
  });

  it.each([
    [{}, 'Amazon Bedrock Data Automation'],
    [{ blueprint_service: 'textract-insights' }, 'Amazon Textract Insights'],
  ])('names the service the profile selects in the confirmation (%j)', async (service, name) => {
    state.fetchVersion.mockResolvedValue(raw(true, service));
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });

    expect(openDialog('Confirm Activate Profile')!.getElement().textContent).toContain(`to blueprints in ${name}`);
  });

  it('shows a failed sync and still activates, as the page did before the split', async () => {
    state.fetchVersion.mockResolvedValue(raw(true));
    state.graphql.mockResolvedValue({ data: { syncBlueprints: { success: false, error: { message: 'BDA refused' } } } });
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Activate' }));
    await flush();

    expect(screen.getByText('Blueprint sync error')).toBeInTheDocument();
    expect(screen.getByText('BDA refused')).toBeInTheDocument();
    expect(state.setActiveVersion).toHaveBeenCalledWith('bda-profile');
  });

  it('activates nothing when the dialog is cancelled', async () => {
    state.fetchVersion.mockResolvedValue(raw(true));
    renderPage();
    await act(async () => {
      await state.table.onActivateVersion('bda-profile');
    });
    openDialog('Confirm Activate Profile')!.findFooter()!.findButton()!.click();
    await flush();

    expect(state.graphql).not.toHaveBeenCalled();
    expect(state.setActiveVersion).not.toHaveBeenCalled();
  });
});

describe('creating a profile on the list', () => {
  it("opens the new profile's page", async () => {
    renderPage();
    await act(async () => {
      await state.onCreated!('my-copy', []);
    });

    expect(seen.path).toBe('/documents/config/my-copy');
  });

  it('shows the warnings the save returned with the confirmation (#2365)', async () => {
    renderPage();
    await act(async () => {
      await state.onCreated!('my-copy', ['The routing rules copied unchanged do not pass the save checks.']);
    });

    expect(state.setSuccessMessage).toHaveBeenCalledWith(
      'Created configuration profile "my-copy". The routing rules copied unchanged do not pass the save checks.',
    );
  });
});
