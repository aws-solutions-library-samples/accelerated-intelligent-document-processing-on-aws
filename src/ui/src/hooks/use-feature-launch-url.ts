// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useState } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, type NoMessageValues } from 'react-intl';

import { GET_FEATURE_LAUNCH_URL } from '../graphql/feature-platform';
import type { FeatureLaunchUrl } from '../types/feature-platform';
import { extractGraphQLErrorMessage, UiError } from './utils/graphql-error';

const logger = new ConsoleLogger('useFeatureLaunchUrl');

const messages = defineMessages<{ noLaunchUrl: NoMessageValues }>({
  noLaunchUrl: {
    id: 'featurePage.noLaunchUrl',
    defaultMessage: 'No launch URL returned from the server',
    description: "Error on an installed extension's page when the server gave no address to open the extension at and gave no reason.",
  },
});

interface UseFeatureLaunchUrlReturn {
  /** Fetch a CloudFormation Console quick-create URL for a given feature. */
  fetch: (featureId: string, version?: string) => Promise<FeatureLaunchUrl>;
  loading: boolean;
  error: Error | null;
}

/**
 * Admin-only: fetches a pre-filled CFN Console quick-create URL.
 *
 * The server-side resolver rejects non-Admin callers, so consumers should
 * still hide the button from non-admins in the UI (cosmetic gate), but
 * either layer enforces the rule.
 */
export default function useFeatureLaunchUrl(): UseFeatureLaunchUrlReturn {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<Error | null>(null);

  const fetch = useCallback(async (featureId: string, version?: string) => {
    setLoading(true);
    setError(null);
    try {
      const client = generateClient();
      const resp = (await client.graphql({
        query: GET_FEATURE_LAUNCH_URL,
        variables: { featureId, version: version ?? null },
      })) as { data?: { getFeatureLaunchUrl?: FeatureLaunchUrl } };
      const url = resp.data?.getFeatureLaunchUrl;
      if (!url) {
        throw new UiError(messages.noLaunchUrl);
      }
      return url;
    } catch (e) {
      logger.error(`getFeatureLaunchUrl failed for ${featureId}:`, e);
      // An error raised here is kept as it is, so the screen words it in the UI's language.
      const err = e instanceof UiError ? e : new Error(extractGraphQLErrorMessage(e));
      setError(err);
      throw err;
    } finally {
      setLoading(false);
    }
  }, []);

  return { fetch, loading, error };
}
