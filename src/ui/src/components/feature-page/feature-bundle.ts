// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Loading a feature's UMD bundle, and the registry of the features that have
 * registered. FeatureLoader renders a registered feature's Component; the side
 * navigation reads a registered feature's `nav` and subscribes, so a section
 * appears the moment the bundle registers.
 */

import { useSyncExternalStore } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages } from 'react-intl';

import type { FeatureRegistration } from '../../types/feature-platform';
import { installFeatureHostGlobals } from './feature-host-globals';
import { UiError } from '../../hooks/utils/graphql-error';

const logger = new ConsoleLogger('FeatureBundle');

/**
 * Time after which we give up waiting for the feature bundle to register.
 * The bundle has to execute and call `window.IdpFeatures.register(...)`; if
 * that hasn't happened by 30s we assume something is wrong with the bundle.
 */
const LOAD_TIMEOUT_MS = 30_000;

/** Why an extension's bundle did not load. The feature id, the URL and the function call are code and stay as they are. */
const messages = defineMessages<{
  timedOut: { readonly featureId: string; readonly ms: string };
  notRegistered: { readonly featureId: string; readonly url: string };
  loadFailed: { readonly url: string };
}>({
  timedOut: {
    id: 'featurePage.bundle.timedOut',
    defaultMessage: 'Timed out waiting for {featureId} bundle to register ({ms}ms)',
    description:
      "Error under \"Feature failed to load\" on an installed extension's page when the extension's code did not start within the time allowed. {featureId} is the extension's id; {ms} is that time in milliseconds, such as 30000; keep both, and ms, as they are.",
  },
  notRegistered: {
    id: 'featurePage.bundle.notRegistered',
    defaultMessage: "Feature bundle at {url} loaded but did not call window.IdpFeatures.register(''{featureId}'', ...)",
    description:
      "Error under \"Feature failed to load\" on an installed extension's page when the extension's code loaded but did not register itself, so its page cannot be shown. {url} is the address of the code; window.IdpFeatures.register('{featureId}', ...) is the call it should have made, with the extension's id; keep them as they are.",
  },
  loadFailed: {
    id: 'featurePage.bundle.loadFailed',
    defaultMessage: 'Failed to load feature bundle from {url}',
    description:
      'Error under "Feature failed to load" on an installed extension\'s page when the browser could not load the extension\'s code. {url} is the address of that code; keep it as it is.',
  },
});

// Module-level registry: a script is only loaded once even if FeaturePage
// mounts/unmounts. `registrations` holds the Component once the script fires.
const registrations = new Map<string, FeatureRegistration>();
const inflight = new Map<string, Promise<FeatureRegistration>>();
const listeners = new Set<() => void>();
// A new Map on every registration, so useSyncExternalStore sees a change.
let snapshot: ReadonlyMap<string, FeatureRegistration> = new Map();

const publish = (): void => {
  snapshot = new Map(registrations);
  listeners.forEach((listener) => listener());
};

/** The registration of `featureId`, once its bundle has called `register`. */
export const getFeatureRegistration = (featureId: string): FeatureRegistration | undefined => registrations.get(featureId);

const subscribe = (listener: () => void): (() => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};

const getSnapshot = (): ReadonlyMap<string, FeatureRegistration> => snapshot;

/** Every registered feature, re-rendering the caller when another one registers. */
export const useFeatureRegistrations = (): ReadonlyMap<string, FeatureRegistration> =>
  useSyncExternalStore(subscribe, getSnapshot, getSnapshot);

/**
 * Install the `window.IdpFeatures` global if it isn't already. Feature
 * bundles call `window.IdpFeatures.register(featureId, registration)` once
 * their top-level code runs.
 */
function ensureGlobal(): void {
  if (typeof window === 'undefined') return;
  // Expose React / ReactDOM / Cloudscape / aws-amplify / React Router on
  // `window.*` so feature UMD bundles (built with those libraries as rollup
  // externals) can resolve them the moment their <script> tag executes.
  installFeatureHostGlobals();
  if (window.IdpFeatures?.register) return;
  window.IdpFeatures = {
    ...(window.IdpFeatures || {}),
    register: (featureId: string, registration: FeatureRegistration) => {
      logger.info(`Feature ${featureId} registered v${registration.version}`);
      registrations.set(featureId, registration);
      publish();
    },
  };
}

/** The URL of a feature bundle, relative to `index.html` (exported for tests). */
export function buildBundleUrl(uiBundlePath: string): string {
  // Normalise to `./<path>/ui-bundle.js`, relative to index.html, so it
  // resolves under `/` (CloudFront) and `/api/` (API Gateway hosting). The
  // web UI origin serves the feature bundles too, so there is no CORS issue.
  const clean = uiBundlePath.replace(/^\//, '').replace(/\/$/, '');
  return `./${clean}/ui-bundle.js`;
}

/** Loads `featureId`'s bundle once, resolving with its registration. */
export async function loadFeatureBundle(featureId: string, uiBundlePath: string): Promise<FeatureRegistration> {
  ensureGlobal();

  const cached = registrations.get(featureId);
  if (cached) return cached;

  const existing = inflight.get(featureId);
  if (existing) return existing;

  const url = buildBundleUrl(uiBundlePath);
  logger.info(`Loading feature bundle for ${featureId} from ${url}`);

  const promise = new Promise<FeatureRegistration>((resolve, reject) => {
    const script = document.createElement('script');
    script.src = url;
    script.async = true;
    script.crossOrigin = 'anonymous';
    script.dataset.idpFeatureId = featureId;

    const timeoutId: ReturnType<typeof setTimeout> = setTimeout(() => {
      script.onload = null;
      script.onerror = null;
      reject(new UiError(messages.timedOut, { featureId, ms: String(LOAD_TIMEOUT_MS) }));
    }, LOAD_TIMEOUT_MS);

    const cleanup = (): void => {
      clearTimeout(timeoutId);
      script.onload = null;
      script.onerror = null;
    };

    script.onload = () => {
      // The script executed; it should have called register(). Give React one
      // microtask to settle, then check.
      Promise.resolve().then(() => {
        const reg = registrations.get(featureId);
        cleanup();
        if (reg) {
          resolve(reg);
        } else {
          reject(new UiError(messages.notRegistered, { url, featureId }));
        }
      });
    };

    script.onerror = () => {
      cleanup();
      reject(new UiError(messages.loadFailed, { url }));
    };

    document.head.appendChild(script);
  });

  inflight.set(featureId, promise);
  try {
    const reg = await promise;
    return reg;
  } finally {
    inflight.delete(featureId);
  }
}
