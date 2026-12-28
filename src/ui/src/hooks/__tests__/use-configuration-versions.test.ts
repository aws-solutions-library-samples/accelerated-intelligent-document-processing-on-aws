// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Tests for saveAsNewVersion's create-only contract.
 *
 * The backend's `saveAsVersion` path writes straight to the named profile, so a
 * name that is already taken silently REPLACES that profile's configuration with
 * the one being saved. Every caller here means "create a new profile", so the
 * name check belongs in the hook rather than in each modal — this is the second
 * layer behind the modals' inline validation.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';

// Hoisted: the hook creates its GraphQL client at module scope, so the mock
// factory runs before ordinary top-level consts are initialized.
const { graphql, updateConfiguration, configurationRequests } = vi.hoisted(() => ({
  graphql: vi.fn(),
  updateConfiguration: vi.fn(),
  configurationRequests: [] as unknown[],
}));

vi.mock('../../api/client-shim', () => ({
  generateClient: () => ({ graphql }),
}));

vi.mock('../use-configuration', () => ({
  default: (...args: unknown[]) => {
    configurationRequests.push(...args);
    return { updateConfiguration };
  },
}));

vi.mock('../use-user-role', () => ({
  default: () => ({ allowedConfigVersions: null }),
}));

vi.mock('../../graphql/generated', () => ({
  getConfigVersions: 'getConfigVersions',
  getConfigVersion: 'getConfigVersion',
  setActiveVersion: 'setActiveVersion',
  deleteConfigVersion: 'deleteConfigVersion',
}));

import useConfigurationVersions from '../use-configuration-versions';

const VERSIONS = [
  { versionName: 'default', isActive: false, managed: true },
  { versionName: 'lending', isActive: true },
  { versionName: 'experiment', isActive: false },
];

beforeEach(() => {
  graphql.mockReset();
  updateConfiguration.mockReset();
  configurationRequests.length = 0;
  graphql.mockResolvedValue({ data: { getConfigVersions: { success: true, versions: VERSIONS } } });
  updateConfiguration.mockResolvedValue(true);
});

const renderVersions = async () => {
  const { result } = renderHook(() => useConfigurationVersions());
  await waitFor(() => expect(result.current.versions).toHaveLength(3));
  return result;
};

describe('saveAsNewVersion', () => {
  it('creates a profile whose name is not taken', async () => {
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({ extraction: {} }, 'brand-new', 'desc');
    expect(outcome).toEqual({ success: true });
    expect(updateConfiguration).toHaveBeenCalledWith('brand-new', { extraction: {}, saveAsVersion: true }, 'desc', expect.any(Object));
  });

  // #2365: the copy dialog showed only "Failed to save as new version", so a
  // validation refusal looked like a random failure.
  it('returns the reason the save was refused', async () => {
    const reason = "Routing table 'review-routing', rule 'r1': 'Bank-checks' is not a class of this profile";
    updateConfiguration.mockImplementation(
      async (_name: string, _config: unknown, _description: string, report?: { onError?: (message: string) => void }) => {
        report?.onError?.(reason);
        return false;
      },
    );
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({ extraction: {} }, 'brand-new', 'desc');
    expect(outcome).toEqual({ success: false, error: reason });
  });

  // A copy whose routing rules the save checks refuse is saved with a warning.
  it('returns the warnings of a save that succeeds', async () => {
    const warning = "The routing rules copied unchanged from 'lending' do not pass the save checks: …";
    updateConfiguration.mockImplementation(
      async (_name: string, _config: unknown, _description: string, report?: { onWarnings?: (warnings: string[]) => void }) => {
        report?.onWarnings?.([warning]);
        return true;
      },
    );
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({ extraction: {} }, 'brand-new', 'desc');
    expect(outcome).toEqual({ success: true, warnings: [warning] });
  });

  it('returns no reason when the save gives none, for the caller to word', async () => {
    updateConfiguration.mockResolvedValue(false);
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({ extraction: {} }, 'brand-new', 'desc');
    expect(outcome).toEqual({ success: false });
  });

  it('refuses an existing non-active profile instead of overwriting it', async () => {
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({ extraction: {} }, 'experiment', 'desc');
    expect(outcome.success).toBe(false);
    expect(outcome.error).toMatch(/already exists/);
    expect(updateConfiguration).not.toHaveBeenCalled();
  });

  it('refuses the active profile with an explanation of how to proceed', async () => {
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({}, 'lending', 'desc');
    expect(outcome.success).toBe(false);
    expect(outcome.error).toMatch(/active version/);
    expect(updateConfiguration).not.toHaveBeenCalled();
  });

  it('refuses the reserved name "default"', async () => {
    const result = await renderVersions();
    const outcome = await result.current.saveAsNewVersion({}, 'default', 'desc');
    expect(outcome.success).toBe(false);
    expect(outcome.error).toMatch(/reserved/);
    expect(updateConfiguration).not.toHaveBeenCalled();
  });
});

describe('list readiness', () => {
  it('fetches no configuration profile of its own', async () => {
    await renderVersions();
    expect(configurationRequests.length).toBeGreaterThan(0);
    expect(configurationRequests.every((name) => name === null)).toBe(true);
  });

  it('reports loaded only once the list has answered', async () => {
    let answer: (value: unknown) => void = () => {};
    graphql.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    const { result } = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(result.current.loading).toBe(true));
    expect(result.current.loaded).toBe(false);
    answer({ data: { getConfigVersions: { success: true, versions: VERSIONS } } });
    await waitFor(() => expect(result.current.loaded).toBe(true));
    expect(result.current.versions).toHaveLength(3);
  });

  it('reports loaded with the error when the list request fails', async () => {
    graphql.mockReset();
    graphql.mockResolvedValue({ data: { getConfigVersions: { success: false, error: { message: 'Unauthorized' } } } });
    const { result } = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(result.current.loaded).toBe(true));
    expect(result.current.error).toBe('Unauthorized');
    expect(result.current.versions).toEqual([]);
  });
});
