// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useState } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';

import { LIST_INSTALLED_FEATURES } from '../graphql/feature-platform';
import type { InstalledFeature } from '../types/feature-platform';
import { extractGraphQLErrorMessage } from './utils/graphql-error';

const logger = new ConsoleLogger('useInstalledFeatures');

interface UseInstalledFeaturesReturn {
  features: InstalledFeature[];
  loading: boolean;
  error: Error | null;
  /**
   * True when the read failed because this deployment has no feature platform
   * (EnableFeaturePlatform=false), so there are no installed extensions; false for any
   * other failure, where the list is simply not known. `error` is set in both cases.
   * Always set by the hook; optional so a mock that predates it still types, and a
   * reader takes a missing value as false (the list not known), never as "off".
   */
  featurePlatformOff?: boolean;
  refresh: () => Promise<void>;
  /** Convenience selector for a single feature by id. */
  byId: (featureId: string) => InstalledFeature | undefined;
}

/**
 * Whether a failed listInstalledFeatures call means the operation is not routable in
 * this deployment. With EnableFeaturePlatform=false the REST dispatcher has an empty
 * function ARN for it and answers 404 with errorType "NotFound" ("operation not routable
 * here", distinct from a "ResourceNotFound"), which the REST client rethrows as
 * `{ errors: [...] }`. Every other failure (network, access, a resolver error) is not.
 */
export const isFeaturePlatformOff = (e: unknown): boolean => {
  const errors = (e as { errors?: unknown } | null | undefined)?.errors;
  return Array.isArray(errors) && errors.some((x) => (x as { errorType?: unknown } | null)?.errorType === 'NotFound');
};

/**
 * Returns the list of features currently registered in InstalledFeatures.
 *
 * Callable on any signed-in page (Viewer and up). The nav renderer uses this
 * to populate the "Extensions" section, and FeaturePage uses it
 * to decide whether a feature is installed (and at what version).
 */
export default function useInstalledFeatures(): UseInstalledFeaturesReturn {
  const [features, setFeatures] = useState<InstalledFeature[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<Error | null>(null);
  const [featurePlatformOff, setFeaturePlatformOff] = useState<boolean>(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    setFeaturePlatformOff(false);
    try {
      const client = generateClient();
      const resp = (await client.graphql({ query: LIST_INSTALLED_FEATURES })) as {
        data?: { listInstalledFeatures?: InstalledFeature[] };
      };
      setFeatures(resp.data?.listInstalledFeatures ?? []);
    } catch (e) {
      // `EnableFeaturePlatform=false` case: the resolver won't exist and the
      // dispatcher answers NotFound. Swallow it and show an empty list; any other
      // failure is reported through `error` with featurePlatformOff false.
      logger.warn('listInstalledFeatures failed (feature platform not enabled?):', e);
      setFeatures([]);
      setFeaturePlatformOff(isFeaturePlatformOff(e));
      setError(new Error(extractGraphQLErrorMessage(e)));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  const byId = useCallback((featureId: string) => features.find((f) => f.featureId === featureId), [features]);

  return { features, loading, error, featurePlatformOff, refresh, byId };
}
