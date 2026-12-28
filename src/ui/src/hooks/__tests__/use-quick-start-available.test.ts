// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import useQuickStartAvailable from '../use-quick-start-available';

const { role, profile } = vi.hoisted(() => ({ role: { isAdmin: true }, profile: { hookOnly: false } }));
vi.mock('../use-user-role', () => ({ default: () => role }));
vi.mock('../use-active-profile-hook-only', () => ({ default: () => profile.hookOnly }));

const available = (flag: string, isAdmin: boolean, hookOnly = false) => {
  vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', flag);
  role.isAdmin = isAdmin;
  profile.hookOnly = hookOnly;
  return renderHook(() => useQuickStartAvailable()).result.current;
};

describe('useQuickStartAvailable', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    role.isAdmin = true;
    profile.hookOnly = false;
  });

  it('offers Quick Start to an Admin when the stack leaves it on', () => {
    expect(available('true', true)).toBe(true);
  });

  it('offers it to nobody else, since Quick Start is Admin-only whoever may create a profile', () => {
    expect(available('true', false)).toBe(false);
  });

  it('offers it to nobody when the stack turns it off', () => {
    expect(available('false', true)).toBe(false);
  });

  it('offers it to nobody while the active profile is hook-only, as its agent has no hook path', () => {
    expect(available('true', true, true)).toBe(false);
  });
});
