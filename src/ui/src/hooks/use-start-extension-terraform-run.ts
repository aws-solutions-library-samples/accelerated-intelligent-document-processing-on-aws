// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { useCallback, useState } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';

import { START_EXTENSION_TERRAFORM_RUN } from '../graphql/feature-platform';
import type { ExtensionTerraformAction, ExtensionTerraformRun } from '../types/feature-platform';
import { extractGraphQLErrorMessage, raisedErrorMessages, UiError } from './utils/graphql-error';

const logger = new ConsoleLogger('useStartExtensionTerraformRun');

/**
 * Thrown by `start` when the server refused the run because another run for the
 * extension is still in progress (HTTP 409, `errorType: "Conflict"`). The caller
 * attaches to that run instead.
 */
export class ExtensionTerraformRunConflictError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ExtensionTerraformRunConflictError';
  }
}

/**
 * True when the API refused the call as a conflict. The REST client passes the
 * dispatcher's `{ errors: [{ message, errorType }] }` body through and drops the
 * HTTP status, so the error type is the signal.
 */
export function isConflictError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const errors = (err as { errors?: Array<{ errorType?: string }> }).errors;
  return Array.isArray(errors) && errors.some((e) => e?.errorType === 'Conflict');
}

interface UseStartExtensionTerraformRunReturn {
  /**
   * Start the extension Terraform runner for one action. Rejects with an
   * `ExtensionTerraformRunConflictError` when a run is already in progress, and
   * with an `Error` carrying the server's message otherwise.
   */
  start: (featureId: string, action: ExtensionTerraformAction) => Promise<ExtensionTerraformRun>;
  loading: boolean;
  /** The last failure that was not a conflict. */
  error: Error | null;
}

/**
 * Admin-only, Terraform host with the runner on: starts an ECS task that applies an
 * extension's published Terraform module in this account. The server refuses a
 * non-Admin caller, a host without the runner, and a second run while one is in
 * progress.
 */
export default function useStartExtensionTerraformRun(): UseStartExtensionTerraformRunReturn {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<Error | null>(null);

  const start = useCallback(async (featureId: string, action: ExtensionTerraformAction) => {
    setLoading(true);
    setError(null);
    try {
      const client = generateClient();
      const resp = (await client.graphql({
        query: START_EXTENSION_TERRAFORM_RUN,
        variables: { featureId, action },
      })) as { data?: { startExtensionTerraformRun?: ExtensionTerraformRun | null } };
      const run = resp.data?.startExtensionTerraformRun;
      if (!run) {
        throw new UiError(raisedErrorMessages.noRun);
      }
      return run;
    } catch (e) {
      if (isConflictError(e)) {
        logger.info(`startExtensionTerraformRun refused for ${featureId}: a run is in progress`);
        throw new ExtensionTerraformRunConflictError(extractGraphQLErrorMessage(e));
      }
      logger.error(`startExtensionTerraformRun failed for ${featureId} (${action}):`, e);
      // An error raised here is kept as it is, so the screen words it in the UI's language.
      const err = e instanceof UiError ? e : new Error(extractGraphQLErrorMessage(e));
      setError(err);
      throw err;
    } finally {
      setLoading(false);
    }
  }, []);

  return { start, loading, error };
}
