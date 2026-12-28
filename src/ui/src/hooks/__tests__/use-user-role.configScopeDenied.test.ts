// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * `configScopeDenied`: the caller's configuration scope as the server resolves it
 * (#2992). Under `TenantIsolationMode=Strict` an unscoped Author's stored scope is
 * empty, which reads as unrestricted, while the server resolves it to no profile;
 * `getMyProfile` reports that, and the hook passes it on.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const fetchSharedAuthSession = vi.fn();
const graphql = vi.fn();

vi.mock('../../api/auth-session', () => ({
  fetchSharedAuthSession: (...args: unknown[]) => fetchSharedAuthSession(...args),
}));
vi.mock('../../api/client-shim', () => ({
  generateClient: () => ({ graphql: (...args: unknown[]) => graphql(...args) }),
}));

import useUserRole, { resetSharedProfileScope } from '../use-user-role';

const session = (groups: string[]) => ({ tokens: { idToken: { payload: { 'cognito:groups': groups, sub: 'sub-1' } } } });
const profile = (fields: Record<string, unknown>) => ({ data: { getMyProfile: fields } });

describe('useUserRole configScopeDenied', () => {
  beforeEach(() => {
    fetchSharedAuthSession.mockReset();
    graphql.mockReset();
    resetSharedProfileScope();
  });

  it('reports a caller the server resolves to no profile, with an empty stored scope', async () => {
    fetchSharedAuthSession.mockResolvedValue(session(['Author']));
    graphql.mockResolvedValue(profile({ allowedConfigVersions: null, configScopeDenied: true }));
    const { result } = renderHook(() => useUserRole());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.configScopeDenied).toBe(true);
    expect(result.current.allowedConfigVersions).toBeNull();
  });

  it('is false when the server says so, or says nothing (an older server)', async () => {
    fetchSharedAuthSession.mockResolvedValue(session(['Author']));
    graphql.mockResolvedValue(profile({ allowedConfigVersions: null, configScopeDenied: false }));
    const first = renderHook(() => useUserRole());
    await waitFor(() => expect(first.result.current.loading).toBe(false));
    expect(first.result.current.configScopeDenied).toBe(false);

    resetSharedProfileScope();
    graphql.mockResolvedValue(profile({ allowedConfigVersions: null }));
    const second = renderHook(() => useUserRole());
    await waitFor(() => expect(second.result.current.loading).toBe(false));
    expect(second.result.current.configScopeDenied).toBe(false);
  });

  it('is false for an Admin, whose profile is not read', async () => {
    fetchSharedAuthSession.mockResolvedValue(session(['Admin']));
    const { result } = renderHook(() => useUserRole());
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(graphql).not.toHaveBeenCalled();
    expect(result.current.configScopeDenied).toBe(false);
  });
});
