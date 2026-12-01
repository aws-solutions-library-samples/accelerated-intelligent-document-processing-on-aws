// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The Discovery panels offer, as the profile to save into, only the profiles the
// signed-in user may write. The server reports that per profile as
// `adminOnlyWrite` (ConfigurationManager.profile_write_refusal's rule) and refuses
// a write into any other; these pin the helpers and both panels' use of them.
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import type { ConfigVersion } from '../../test-studio/utils/configVersionUtils';

const { graphql, state } = vi.hoisted(() => ({
  graphql: vi.fn(),
  state: {
    isAdmin: false,
    roleLoading: false,
    versions: [] as { versionName: string; isActive?: boolean; adminOnlyWrite?: boolean | null }[],
  },
}));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../api/discovery-zip-upload', () => ({ uploadDiscoveryZip: vi.fn() }));
vi.mock('../../../graphql/generated', () => ({
  uploadDiscoveryDocument: 'uploadDiscoveryDocument',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
  autoDetectSections: 'autoDetectSections',
  startMultiDocDiscovery: 'startMultiDocDiscovery',
  getConfigVersion: 'getConfigVersion',
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket' } }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: state.isAdmin, canWrite: true, loading: state.roleLoading, sessionError: false }),
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: state.versions,
    loading: false,
    getVersionOptions: () => state.versions.map((v) => ({ value: v.versionName, label: v.versionName })),
    fetchVersions: async () => state.versions,
  }),
}));

import DiscoveryPanel from '../DiscoveryPanel';
import MultiDocDiscoveryPanel from '../MultiDocDiscoveryPanel';
import { mayWriteProfile, writableProfileOptions } from '../writableProfiles';

const SERVER_LISTING = [
  { versionName: 'default', isActive: true, adminOnlyWrite: true },
  { versionName: 'lending-package-sample', adminOnlyWrite: true },
  { versionName: 'team-invoices', adminOnlyWrite: false },
  { versionName: 'unreported' },
];
const NONE_WRITABLE = 'No configuration profile you can save to';

/** The form's Create profile button, not the one in the (closed) Create profile modal's footer. */
const createProfileButtons = (): HTMLElement[] =>
  screen.queryAllByRole('button', { name: 'Create profile' }).filter((button) => !button.closest('[role="dialog"]'));

beforeEach(() => {
  graphql.mockReset();
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
    return { data: {} };
  });
  state.isAdmin = false;
  state.roleLoading = false;
  state.versions = SERVER_LISTING;
});

const renderInApp = (panel: React.ReactElement) => {
  const view = render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter>{panel}</MemoryRouter>
    </IntlProvider>,
  );
  return { ...view, wrapper: createWrapper(view.container) };
};

const offeredProfiles = (wrapper: ReturnType<typeof createWrapper>): string[] => {
  const select = wrapper.findSelect()!;
  select.openDropdown();
  return select
    .findDropdown()
    .findOptions()
    .map((option) => option.getElement().textContent ?? '');
};

describe('mayWriteProfile', () => {
  const version = (adminOnlyWrite?: boolean | null): ConfigVersion => ({ versionName: 'p', adminOnlyWrite });

  it('lets an Admin write every profile', () => {
    expect([true, false, null, undefined].every((flag) => mayWriteProfile(version(flag), true))).toBe(true);
    expect(mayWriteProfile(undefined, true)).toBe(true);
  });

  it('lets anyone else write only a profile the server reported as not Admin-only', () => {
    expect(mayWriteProfile(version(false), false)).toBe(true);
    expect(mayWriteProfile(version(true), false)).toBe(false);
    expect(mayWriteProfile(version(null), false)).toBe(false);
    expect(mayWriteProfile(version(undefined), false)).toBe(false);
    expect(mayWriteProfile(undefined, false)).toBe(false);
  });

  it('filters picker options to the writable profiles, keeping their order', () => {
    const options = SERVER_LISTING.map((v) => ({ value: v.versionName, label: v.versionName }));
    expect(writableProfileOptions(options, SERVER_LISTING, false).map((o) => o.value)).toEqual(['team-invoices']);
    expect(writableProfileOptions(options, SERVER_LISTING, true)).toBe(options);
  });
});

describe('DiscoveryPanel profile picker', () => {
  it('offers an Author only the profiles they may write, and selects one of them', async () => {
    const { wrapper } = renderInApp(<DiscoveryPanel />);
    await waitFor(() => expect(wrapper.findSelect()!.findTrigger().getElement().textContent).toContain('team-invoices'));
    expect(offeredProfiles(wrapper)).toEqual(['team-invoices']);
    expect(createProfileButtons()).toHaveLength(0);
    expect(screen.queryByText(NONE_WRITABLE)).toBeNull();
  });

  it('tells an Author with no writable profile why, and offers nothing to start', async () => {
    state.versions = SERVER_LISTING.filter((v) => v.adminOnlyWrite !== false);
    const { wrapper } = renderInApp(<DiscoveryPanel />);
    expect(await screen.findByText(NONE_WRITABLE)).toBeTruthy();
    expect(screen.getByText(/can be changed by an Admin only/)).toBeTruthy();
    expect(wrapper.findSelect()!.isDisabled()).toBe(true);
    expect((screen.getByRole('button', { name: /Start Discovery/ }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('says nothing about writable profiles while the role is still loading', async () => {
    state.roleLoading = true;
    const { wrapper } = renderInApp(<DiscoveryPanel />);
    await waitFor(() => expect(wrapper.findSelect()).toBeTruthy());
    expect(screen.queryByText(NONE_WRITABLE)).toBeNull();
    // Nothing is offered either, not even the profiles a non-Admin may write.
    expect(wrapper.findSelect()!.isDisabled()).toBe(true);
    // No default is chosen before the role is known.
    expect(wrapper.findSelect()!.findTrigger().getElement().textContent).not.toContain('default');
  });

  it('offers an Admin every profile, and Create profile', async () => {
    state.isAdmin = true;
    const { wrapper } = renderInApp(<DiscoveryPanel />);
    await waitFor(() => expect(wrapper.findSelect()!.findTrigger().getElement().textContent).toContain('default'));
    expect(offeredProfiles(wrapper)).toEqual(SERVER_LISTING.map((v) => v.versionName));
    expect(createProfileButtons()).toHaveLength(1);
    expect(screen.queryByText(NONE_WRITABLE)).toBeNull();
  });
});

describe('MultiDocDiscoveryPanel profile picker', () => {
  it('offers an Author only the profiles they may write', async () => {
    const { wrapper } = renderInApp(<MultiDocDiscoveryPanel />);
    await waitFor(() => expect(wrapper.findSelect()).toBeTruthy());
    expect(offeredProfiles(wrapper)).toEqual(['team-invoices']);
    expect(createProfileButtons()).toHaveLength(0);
  });

  it('tells an Author with no writable profile why', async () => {
    state.versions = SERVER_LISTING.filter((v) => v.adminOnlyWrite !== false);
    const { wrapper } = renderInApp(<MultiDocDiscoveryPanel />);
    expect(await screen.findByText(NONE_WRITABLE)).toBeTruthy();
    expect(wrapper.findSelect()!.isDisabled()).toBe(true);
  });

  it('offers an Admin every profile', async () => {
    state.isAdmin = true;
    const { wrapper } = renderInApp(<MultiDocDiscoveryPanel />);
    await waitFor(() => expect(wrapper.findSelect()).toBeTruthy());
    expect(offeredProfiles(wrapper)).toEqual(SERVER_LISTING.map((v) => v.versionName));
  });
});
