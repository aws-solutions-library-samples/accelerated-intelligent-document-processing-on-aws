// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The configuration a test run captured, as the results page's Config export
 * holds it. `getTestRun` leaves the configuration out unless its `includeConfig`
 * argument is `true` (#2701), because on a profile with one class per document
 * it is most of the reply, so the page fetches it when the export is opened and
 * keeps it keyed by the run it belongs to.
 */

import { generateClient } from '../../api/client-shim';
import { getTestRunConfig } from '../../graphql/generated';

const client = generateClient();

export interface RunConfig {
  testRunId: string;
  config: unknown;
}

/** The held configuration when it belongs to `testRunId`, else null. */
export const configForRun = (held: RunConfig | null, testRunId: unknown): unknown =>
  held && held.testRunId === testRunId ? held.config : null;

/**
 * The configuration of `testRunId`: the held one when it is that run's,
 * otherwise what `fetchConfig` returns. Null when the run has none to give or
 * the fetch fails, which the caller reports; a failure is logged, never thrown.
 */
export const loadRunConfig = async (
  held: RunConfig | null,
  testRunId: string,
  fetchConfig: (testRunId: string) => Promise<unknown>,
): Promise<RunConfig | null> => {
  if (configForRun(held, testRunId)) return held;
  try {
    const config = await fetchConfig(testRunId);
    return config ? { testRunId, config } : null;
  } catch (err) {
    console.error('Failed to load the test run configuration:', err);
    return null;
  }
};

/**
 * Fetch a run's captured configuration. The REST transport sends the call's
 * `variables` and never a literal argument written in the operation document,
 * so `includeConfig` is passed here as a variable.
 */
export const fetchRunConfig = async (testRunId: string): Promise<unknown> => {
  const result = await client.graphql({
    query: getTestRunConfig,
    variables: { testRunId, includeConfig: true },
  });
  return result.data.getTestRun?.config ?? null;
};
