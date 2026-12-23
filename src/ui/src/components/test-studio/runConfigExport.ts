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
import { parseTestRunConfig } from '../../graphql/awsjson-parsers';
import { getTestRunConfig } from '../../graphql/generated';

const client = generateClient();

export interface RunConfig {
  testRunId: string;
  config: unknown;
}

/**
 * Why the export did not happen: opening it found nothing (the fetch failed, or the
 * run has no configuration), or writing the file from the open dialog failed.
 */
export type RunConfigProblem = 'fetchFailed' | 'noConfig' | 'exportFailed';

/** What opening the export found: the run's configuration, or why there is none. */
export type RunConfigLoad =
  | { readonly runConfig: RunConfig; readonly problem?: never }
  | { readonly problem: RunConfigProblem; readonly runConfig?: never };

/** The held configuration when it belongs to `testRunId`, else null. */
export const configForRun = (held: RunConfig | null, testRunId: unknown): unknown =>
  held && held.testRunId === testRunId ? held.config : null;

/**
 * Whether `config` holds a captured configuration. The resolver answers `{}` for a
 * run that captured none, and the body may sit under `Config`.
 */
export const isCapturedConfig = (config: unknown): boolean => {
  const parsed = parseTestRunConfig(config) as Record<string, unknown> | null;
  if (!parsed) return false;
  const { Config: body = parsed } = parsed;
  return typeof body === 'object' && body !== null && Object.keys(body).length > 0;
};

/**
 * The configuration of `testRunId`: the held one when it is that run's,
 * otherwise what `fetchConfig` returns. When there is none it says why, so the
 * page can tell a failed fetch from a run with no configuration; a failure is
 * logged and reported, never thrown.
 */
export const loadRunConfig = async (
  held: RunConfig | null,
  testRunId: string,
  fetchConfig: (testRunId: string) => Promise<unknown>,
): Promise<RunConfigLoad> => {
  if (held && configForRun(held, testRunId)) return { runConfig: held };
  try {
    const config = await fetchConfig(testRunId);
    return isCapturedConfig(config) ? { runConfig: { testRunId, config } } : { problem: 'noConfig' };
  } catch (err) {
    console.error('Failed to load the test run configuration:', err);
    return { problem: 'fetchFailed' };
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
