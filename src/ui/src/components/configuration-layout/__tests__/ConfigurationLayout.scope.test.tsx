// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Which Configuration Profile the configuration pages open for a caller whose
 * `allowedConfigVersions` scope may exclude `default`.
 *
 * The Configuration Profiles list (`/documents/config`) opens no profile itself: it
 * says plainly when the scope holds none, reports a list that could not be read, and
 * sends a link that names a tab but no profile to the profile it means (the active one
 * in scope). A profile's page (`/documents/config/:profile`) asks for the profile its
 * route names, straight away, and for nothing else.
 *
 * The profile list, the role and the library hooks are mocked at the module boundary;
 * `useConfiguration` runs for real over a mocked transport that refuses `default` the
 * way the server refuses it to a scoped caller and leaves every other profile pending.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, screen, fireEvent } from '@testing-library/react';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';

interface ListedVersion {
  versionName: string;
  isActive?: boolean;
}

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  list: { versions: [] as ListedVersion[], loaded: false, loading: true, error: null as string | null },
  role: { allowedConfigVersions: null as string[] | null, loading: false },
  refused: new Set<string>(),
  fetchVersions: vi.fn(),
  builder: [] as { currentVersionName: string; mergedConfig: unknown }[],
}));

vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: state.graphql }),
}));

vi.mock('@monaco-editor/react', () => ({ default: () => null }));

vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    ...state.list,
    fetchVersions: state.fetchVersions,
    fetchVersion: vi.fn(),
    setActiveVersion: vi.fn(),
    deleteVersion: vi.fn(),
    saveAsNewVersion: vi.fn(),
    getVersionOptions: () => [],
  }),
}));

vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: false, canWrite: true, ...state.role }),
}));

vi.mock('../../../hooks/use-configuration-library', () => ({
  default: () => ({ listConfigurations: vi.fn(), getFile: vi.fn() }),
}));

vi.mock('../../../contexts/settings', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/settings')>()),
  default: () => ({ settings: {} }),
}));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => ({ setSuccessMessage: vi.fn() }),
}));

vi.mock('../ConfigBuilder', () => ({
  default: ({ currentVersionName, mergedConfig }: { currentVersionName: string; mergedConfig: unknown }) => {
    state.builder.push({ currentVersionName, mergedConfig });
    return null;
  },
}));
vi.mock('../ConfigurationVersionsTable', () => ({ default: () => null }));
vi.mock('../ConfigRevisionHistoryPanel', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../common/CreateConfigProfileModal', () => ({ default: () => null }));

import { ConfigurationProfileRoute, ConfigurationProfilesRoute } from '../../../routes/ConfigurationRoutes';

const SCOPE = ['tenant-a_*'];
const IN_SCOPE: ListedVersion[] = [{ versionName: 'tenant-a_dev' }, { versionName: 'tenant-a_prod' }];

const seen = { path: '' };
const Where = () => {
  const location = useLocation();
  seen.path = `${location.pathname}${location.search}`;
  return null;
};

const page = (entry: string) => (
  <MemoryRouter initialEntries={[entry]}>
    <Routes>
      <Route path="/documents/config" element={<ConfigurationProfilesRoute />} />
      <Route path="/documents/config/:profile" element={<ConfigurationProfileRoute />} />
    </Routes>
    <Where />
  </MemoryRouter>
);

const listLoading = () => {
  state.list = { versions: [], loaded: false, loading: true, error: null };
};

const listAnswered = (versions: ListedVersion[], error: string | null = null) => {
  state.list = { versions, loaded: true, loading: false, error };
};

const scopedTo = (scope: string[] | null) => {
  state.role = { allowedConfigVersions: scope, loading: false };
  state.refused = new Set(scope ? ['default'] : []);
};

const requestedProfiles = () => state.graphql.mock.calls.map(([args]) => args?.variables?.versionName).filter((name) => name !== undefined);

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockImplementation(({ variables }: { variables?: { versionName?: string } }) => {
    const name = variables?.versionName ?? '';
    if (state.refused.has(name)) {
      return Promise.resolve({
        data: {
          getConfigVersion: {
            success: false,
            error: { type: 'Unauthorized', message: `Access denied: version '${name}' is not in your allowed scope` },
          },
        },
      });
    }
    return new Promise(() => {});
  });
  state.fetchVersions.mockReset();
  state.builder = [];
  seen.path = '';
  listLoading();
  scopedTo(null);
});

describe('the profile page', () => {
  it('opens the profile its route names straight away, before the list answers, and never asks for default', async () => {
    scopedTo(SCOPE);
    renderWithIntl(page('/documents/config/tenant-a_prod'));
    await settle();

    expect(requestedProfiles()).toEqual(['tenant-a_prod']);
    expect(screen.getByText('Loading configuration...')).toBeInTheDocument();
    expect(screen.queryByText('Error loading configuration')).not.toBeInTheDocument();
  });

  it('says a profile the list does not hold was not found, with a way back to the list', async () => {
    scopedTo(SCOPE);
    listAnswered(IN_SCOPE);
    renderWithIntl(page('/documents/config/tenant-b_prod'));
    await settle();

    expect(screen.getByText('Configuration profile not found')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Go to Configuration Profiles' }).getAttribute('href')).toBe('#/documents/config');
  });

  it('does not call the stack-managed default missing when the list answers without it', async () => {
    listAnswered([]);
    renderWithIntl(page('/documents/config/default'));
    await settle();

    expect(requestedProfiles()).toEqual(['default']);
    expect(screen.queryByText('Configuration profile not found')).not.toBeInTheDocument();
  });
});

describe('the profile list — a scoped caller', () => {
  it('asks for no profile while the list loads, or once it answers', async () => {
    scopedTo(SCOPE);
    const { rerender } = renderWithIntl(page('/documents/config'));
    await settle();
    listAnswered(IN_SCOPE);
    rerender(page('/documents/config'));
    await settle();

    expect(requestedProfiles()).toEqual([]);
    expect(seen.path).toBe('/documents/config');
  });

  it('sends a link naming only a tab to the first in-scope profile when the active one is out of scope', async () => {
    scopedTo(SCOPE);
    listAnswered(IN_SCOPE);
    renderWithIntl(page('/documents/config?tab=extraction-schema&highlight=W2'));
    await settle();

    expect(seen.path).toBe('/documents/config/tenant-a_dev?tab=extraction-schema&highlight=W2');
    expect(requestedProfiles()).toEqual(['tenant-a_dev']);
  });

  it('sends such a link to the active profile when it is in scope', async () => {
    scopedTo(SCOPE);
    listAnswered([{ versionName: 'tenant-a_dev' }, { versionName: 'tenant-a_prod', isActive: true }]);
    renderWithIntl(page('/documents/config?tab=routing'));
    await settle();

    expect(seen.path).toBe('/documents/config/tenant-a_prod?tab=routing');
  });
});

describe('the profile list — a scope that holds no profile', () => {
  it('says so plainly instead of showing an error', async () => {
    scopedTo(SCOPE);
    listAnswered([]);
    renderWithIntl(page('/documents/config'));
    await settle();

    expect(screen.getByText('No configuration profiles in your scope')).toBeInTheDocument();
    expect(screen.queryByText('Error loading configuration profiles')).not.toBeInTheDocument();
    expect(requestedProfiles()).toEqual([]);
  });

  it('reports a profile list that could not be read as that, with a retry', async () => {
    scopedTo(SCOPE);
    listAnswered([], 'Failed to fetch versions');
    renderWithIntl(page('/documents/config'));
    await settle();

    expect(screen.getByText('Error loading configuration profiles')).toBeInTheDocument();
    expect(screen.getByText('Failed to fetch versions')).toBeInTheDocument();
    expect(screen.queryByText('No configuration profiles in your scope')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(state.fetchVersions).toHaveBeenCalledTimes(1);
    expect(requestedProfiles()).toEqual([]);
  });
});

describe('the profile list — an unscoped caller', () => {
  it('waits for the list before sending a link naming only a tab, then sends it to the active profile', async () => {
    const { rerender } = renderWithIntl(page('/documents/config?tab=routing'));
    await settle();
    expect(seen.path).toBe('/documents/config?tab=routing');

    listAnswered([{ versionName: 'default' }, { versionName: 'lending', isActive: true }]);
    rerender(page('/documents/config?tab=routing'));
    await settle();
    expect(seen.path).toBe('/documents/config/lending?tab=routing');
  });

  it('does not report an empty scope when the list answers empty', async () => {
    listAnswered([]);
    renderWithIntl(page('/documents/config'));
    await settle();

    expect(screen.queryByText('No configuration profiles in your scope')).not.toBeInTheDocument();
  });
});
