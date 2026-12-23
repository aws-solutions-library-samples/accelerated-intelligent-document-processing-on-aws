// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Whether the ACTIVE configuration profile is hook-only (`requireLambdaHook` on its
 * `getConfigVersions` entry). While it is, the server refuses the features whose model
 * calls have no hook path (`refusedFeatures` in constants/hook-only-policy.json), and
 * the UI does not offer them.
 *
 * One answer for the whole app: the profile list is read once and cached here, and
 * every `useConfigurationVersions().fetchVersions()` (which runs after a profile is
 * activated, saved or deleted) publishes its result into the cache, as does a save
 * through `useConfiguration`. A user whose scope does not cover the active profile
 * gets `false`: the server still refuses the feature, with its reason.
 *
 * Hiding a feature is not security: the server refuses it on its own.
 */
import { useEffect, useSyncExternalStore } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';

import { generateClient } from '../api/client-shim';
import { getConfigVersions } from '../graphql/generated';
import { scopeAllows } from '../utils/config-scope';
import useUserRole from './use-user-role';

const logger = new ConsoleLogger('useActiveProfileHookOnly');

interface ActiveProfile {
  versionName: string;
  requireLambdaHook: boolean;
}

interface Snapshot {
  loaded: boolean;
  active: ActiveProfile | null;
}

let snapshot: Snapshot = { loaded: false, active: null };
let inFlight: Promise<void> | null = null;
const listeners = new Set<() => void>();

const emit = (next: Snapshot): void => {
  snapshot = next;
  listeners.forEach((listener) => listener());
};

/** Records a profile list the server returned (every caller of getConfigVersions may publish it). */
export const publishConfigVersions = (
  versions: ReadonlyArray<{ versionName: string; isActive?: boolean | null; requireLambdaHook?: unknown } | null | undefined>,
): void => {
  const active = versions.find((v) => v?.isActive);
  emit({ loaded: true, active: active ? { versionName: active.versionName, requireLambdaHook: active.requireLambdaHook === true } : null });
};

/** Re-reads the profile list. Concurrent calls share one request. */
export const refreshActiveProfileHookOnly = (): Promise<void> => {
  if (inFlight) return inFlight;
  inFlight = (async () => {
    try {
      const result = await generateClient().graphql({ query: getConfigVersions });
      const response = result.data.getConfigVersions;
      if (response?.success) publishConfigVersions(response.versions ?? []);
      else emit({ ...snapshot, loaded: true });
    } catch (err) {
      // Unknown reads as not hook-only: the server still refuses a refused feature.
      logger.warn('Could not read whether the active profile is hook-only:', err);
      emit({ ...snapshot, loaded: true });
    } finally {
      inFlight = null;
    }
  })();
  return inFlight;
};

/** For tests: forget the cached answer. */
export const resetActiveProfileHookOnly = (): void => {
  inFlight = null;
  emit({ loaded: false, active: null });
};

const subscribe = (listener: () => void): (() => void) => {
  listeners.add(listener);
  return () => listeners.delete(listener);
};

const getSnapshot = (): Snapshot => snapshot;

/** True while the active profile, as this user may see it, is hook-only. */
const useActiveProfileHookOnly = (): boolean => {
  const current = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  const { allowedConfigVersions } = useUserRole();

  useEffect(() => {
    if (!snapshot.loaded && !inFlight) void refreshActiveProfileHookOnly();
  }, []);

  const { active } = current;
  if (!active?.requireLambdaHook) return false;
  return scopeAllows(allowedConfigVersions, active.versionName);
};

export default useActiveProfileHookOnly;
