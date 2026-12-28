// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useEffect, useRef, useState } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, type NoMessageValues } from 'react-intl';

import { GET_EXTENSION_TERRAFORM_CONFIGURATION } from '../graphql/feature-platform';
import type { ExtensionTerraformAction, ExtensionTerraformConfiguration } from '../types/feature-platform';
import { extractGraphQLErrorMessage, UiError } from './utils/graphql-error';

const logger = new ConsoleLogger('useExtensionTerraformConfiguration');

const messages = defineMessages<{ noConfiguration: NoMessageValues }>({
  noConfiguration: {
    id: 'featurePage.terraform.noConfiguration',
    defaultMessage: 'No Terraform configuration returned from the server',
    description:
      'Error in the extension Terraform dialog when the server answered with no Terraform configuration for the extension and gave no reason. Terraform is a product name; keep it as it is.',
  },
});

interface UseExtensionTerraformConfigurationReturn {
  configuration: ExtensionTerraformConfiguration | null;
  loading: boolean;
  error: Error | null;
  /** Read the configuration again. */
  refresh: () => Promise<void>;
}

/**
 * Admin-only, Terraform host: the Terraform root configuration and commands that
 * install, update or uninstall one extension. Reading it applies nothing.
 *
 * Fetched when the hook mounts and whenever the extension or the action changes.
 * The server refuses a non-Admin caller; the UI shows the controls that reach this
 * to Admins only, which is presentation, not access control.
 */
export default function useExtensionTerraformConfiguration(
  featureId: string,
  action: ExtensionTerraformAction,
): UseExtensionTerraformConfigurationReturn {
  const [configuration, setConfiguration] = useState<ExtensionTerraformConfiguration | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<Error | null>(null);
  // An answer that arrives after unmount, or for an earlier (featureId, action), is dropped.
  const requestSeq = useRef(0);

  const refresh = useCallback(async () => {
    const seq = ++requestSeq.current;
    setLoading(true);
    setError(null);
    try {
      const client = generateClient();
      const resp = (await client.graphql({
        query: GET_EXTENSION_TERRAFORM_CONFIGURATION,
        variables: { featureId, action },
      })) as { data?: { getExtensionTerraformConfiguration?: ExtensionTerraformConfiguration | null } };
      const value = resp.data?.getExtensionTerraformConfiguration ?? null;
      if (!value) {
        throw new UiError(messages.noConfiguration);
      }
      if (seq === requestSeq.current) setConfiguration(value);
    } catch (e) {
      logger.error(`getExtensionTerraformConfiguration failed for ${featureId} (${action}):`, e);
      if (seq === requestSeq.current) {
        setConfiguration(null);
        // An error raised here is kept as it is, so the screen words it in the UI's language.
        setError(e instanceof UiError ? e : new Error(extractGraphQLErrorMessage(e)));
      }
    } finally {
      if (seq === requestSeq.current) setLoading(false);
    }
  }, [featureId, action]);

  useEffect(() => {
    void refresh();
    return () => {
      // Invalidate whatever is in flight.
      requestSeq.current += 1;
    };
  }, [refresh]);

  return { configuration, loading, error, refresh };
}
