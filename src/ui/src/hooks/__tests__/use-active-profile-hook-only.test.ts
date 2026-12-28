// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Whether the ACTIVE configuration profile is hook-only: one answer for the app, read
 * from getConfigVersions' `requireLambdaHook` on the active entry, kept current by every
 * read of the profile list (activation and saves re-read it), and false for a user
 * whose scope does not cover the active profile.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ graphql: vi.fn(), scope: null as string[] | null }));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => state.graphql(...a) }) }));
vi.mock('../use-user-role', () => ({ default: () => ({ allowedConfigVersions: state.scope }) }));
vi.mock('../use-configuration', () => ({ default: () => ({ updateConfiguration: vi.fn() }) }));

import useActiveProfileHookOnly, {
  publishConfigVersions,
  refreshActiveProfileHookOnly,
  resetActiveProfileHookOnly,
} from '../use-active-profile-hook-only';
import useConfigurationVersions from '../use-configuration-versions';

const listing = (versions: Record<string, unknown>[]) => ({ data: { getConfigVersions: { success: true, versions } } });

beforeEach(() => {
  resetActiveProfileHookOnly();
  state.scope = null;
  state.graphql.mockReset();
});

describe('useActiveProfileHookOnly', () => {
  it('is true when the active profile is hook-only, read once for every caller', async () => {
    state.graphql.mockResolvedValue(
      listing([
        { versionName: 'default', isActive: false, requireLambdaHook: false },
        { versionName: 'hooked', isActive: true, requireLambdaHook: true },
      ]),
    );
    const first = renderHook(() => useActiveProfileHookOnly());
    const second = renderHook(() => useActiveProfileHookOnly());

    await waitFor(() => expect(first.result.current).toBe(true));
    expect(second.result.current).toBe(true);
    expect(state.graphql).toHaveBeenCalledTimes(1);
  });

  it('is false when the active profile is not hook-only, or names no setting', async () => {
    state.graphql.mockResolvedValue(
      listing([
        { versionName: 'hooked', isActive: false, requireLambdaHook: true },
        { versionName: 'default', isActive: true },
      ]),
    );
    const { result } = renderHook(() => useActiveProfileHookOnly());

    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(result.current).toBe(false);
  });

  it('follows a later read of the profile list, as after an activation or a save', async () => {
    state.graphql.mockResolvedValue(listing([{ versionName: 'default', isActive: true, requireLambdaHook: false }]));
    const { result } = renderHook(() => useActiveProfileHookOnly());
    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(result.current).toBe(false);

    act(() => publishConfigVersions([{ versionName: 'hooked', isActive: true, requireLambdaHook: true }]));
    expect(result.current).toBe(true);

    state.graphql.mockResolvedValue(listing([{ versionName: 'hooked', isActive: true, requireLambdaHook: false }]));
    await act(async () => {
      await refreshActiveProfileHookOnly();
    });
    expect(result.current).toBe(false);
  });

  it("is kept current by the profile pages' own reads of the list", async () => {
    state.graphql.mockResolvedValue(listing([{ versionName: 'default', isActive: true, requireLambdaHook: false }]));
    const { result } = renderHook(() => useActiveProfileHookOnly());
    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(result.current).toBe(false);

    // The Configuration pages re-read the list after an activation or a save.
    state.graphql.mockResolvedValue(listing([{ versionName: 'hooked', isActive: true, requireLambdaHook: true }]));
    const versions = renderHook(() => useConfigurationVersions());
    await act(async () => {
      await versions.result.current.fetchVersions();
    });
    expect(result.current).toBe(true);
  });

  it('is false for a user whose scope does not cover the active profile', async () => {
    state.scope = ['tenant-a_*'];
    state.graphql.mockResolvedValue(listing([{ versionName: 'hooked', isActive: true, requireLambdaHook: true }]));
    const { result } = renderHook(() => useActiveProfileHookOnly());

    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(result.current).toBe(false);

    act(() => publishConfigVersions([{ versionName: 'tenant-a_claims', isActive: true, requireLambdaHook: true }]));
    expect(result.current).toBe(true);
  });

  it('is false when the list cannot be read: the server still refuses the feature', async () => {
    state.graphql.mockRejectedValue(new Error('network'));
    const { result } = renderHook(() => useActiveProfileHookOnly());

    await waitFor(() => expect(state.graphql).toHaveBeenCalled());
    expect(result.current).toBe(false);
  });
});
