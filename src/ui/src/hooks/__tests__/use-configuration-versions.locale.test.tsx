// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The profile lists mark the active profile in the UI's language: the label is
 * `lending (actif)` in French (Canada), where it was `lending (Active)` in every
 * language (#3061). Upload Documents, the Reprocess and Skip All Reviews by profile
 * dialogs and the other profile lists all read their options from this hook. Without
 * an `IntlProvider` (a bare hook test) the label stays the English.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';

import frCA from '../../i18n/fr-CA.json';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../use-configuration', () => ({ default: () => ({ updateConfiguration: vi.fn() }) }));
vi.mock('../use-user-role', () => ({ default: () => ({ allowedConfigVersions: null }) }));
vi.mock('../../graphql/generated', () => ({
  getConfigVersions: 'getConfigVersions',
  getConfigVersion: 'getConfigVersion',
  setActiveVersion: 'setActiveVersion',
  deleteConfigVersion: 'deleteConfigVersion',
}));

import useConfigurationVersions from '../use-configuration-versions';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const VERSIONS = [
  { versionName: 'lending', isActive: true, description: 'Lending packets' },
  { versionName: 'experiment', isActive: false },
];

beforeEach(() => {
  graphql.mockReset();
  graphql.mockResolvedValue({ data: { getConfigVersions: { success: true, versions: VERSIONS } } });
});

const optionsIn = async (wrapper?: React.JSXElementConstructor<{ children: React.ReactNode }>) => {
  const { result } = renderHook(() => useConfigurationVersions(), { wrapper });
  await waitFor(() => expect(result.current.versions).toHaveLength(2));
  return result.current.getVersionOptions();
};

describe('the active profile in the profile lists', () => {
  it('is marked in French (Canada)', async () => {
    const options = await optionsIn(({ children }) => (
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        {children}
      </IntlProvider>
    ));
    expect(options).toEqual([
      { label: 'experiment', value: 'experiment' },
      { label: 'lending (actif) - Lending packets', value: 'lending' },
    ]);
  });

  it('is marked in English under English', async () => {
    const options = await optionsIn(({ children }) => (
      <IntlProvider locale="en" defaultLocale="en">
        {children}
      </IntlProvider>
    ));
    expect(options.find((option) => option.value === 'lending')?.label).toBe('lending (Active) - Lending packets');
  });

  it('keeps the English label without a provider', async () => {
    const options = await optionsIn();
    expect(options.find((option) => option.value === 'lending')?.label).toBe('lending (Active) - Lending packets');
  });
});
