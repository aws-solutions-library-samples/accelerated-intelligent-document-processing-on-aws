// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page fetches a run's captured configuration only when it exports
 * it (#2701). `getTestRun` leaves the configuration out unless its
 * `includeConfig` argument is `true`, because on a profile with one class per
 * document it is most of the reply and the reply's size limit is what bounds the
 * per-field detail the page can show.
 *
 * Two operations carry that: `getTestRun`, which the page loads the results
 * with and which must not ask for the configuration, and `getTestRunConfig`,
 * which the Config export calls. The second is driven through the REAL
 * `createRestClient` with only `fetch`, the token and the base URL stubbed,
 * because the REST transport sends the call's `variables` and never a literal
 * argument written in the operation document, so `includeConfig` has to arrive
 * as a variable or the export silently finds no configuration. The component's
 * call site is read rather than rendered, as in the other TestResults tests.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../aws-exports', () => ({ apiBaseUrl: 'https://api.example.test' }));
vi.mock('../../../api/auth-session', () => ({
  fetchSharedAuthSession: async () => ({ tokens: { idToken: { toString: () => 'id-token' } } }),
}));

import { createRestClient } from '../../../api/rest-client';
import { getTestRun, getTestRunConfig } from '../../../graphql/generated';

const SOURCE = readFileSync(join(__dirname, '..', 'TestResults.tsx'), 'utf-8');

function serve(body: Record<string, unknown>) {
  const calls: Array<{ field: string; args: Record<string, unknown> }> = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: { body?: string }) => {
      calls.push({ field: String(url).split('/op/')[1], args: JSON.parse(init?.body ?? '{}').arguments });
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('TestResults fetches the configuration on demand', () => {
  it('sends includeConfig to getTestRun and reads config from the reply', async () => {
    const config = { Config: { classes: [{ $id: 'W2' }] } };
    const calls = serve({ testRunId: 'run-1', config });

    const result = await createRestClient().graphql({
      query: getTestRunConfig,
      variables: { testRunId: 'run-1', includeConfig: true },
    });

    expect(calls).toEqual([{ field: 'getTestRun', args: { testRunId: 'run-1', includeConfig: true } }]);
    expect(result.data.getTestRun?.config).toEqual(config);
  });

  it('does not ask for the configuration when loading the results', () => {
    expect(getTestRun).not.toMatch(/includeConfig/);
    expect(getTestRun).not.toMatch(/^\s*config\s*$/m);
  });

  it('calls getTestRunConfig with includeConfig true from the export', () => {
    expect(SOURCE).toMatch(/query: getTestRunConfig,\s*variables: \{ testRunId: runId, includeConfig: true \}/);
    // The export reads the fetched configuration, not the results reply.
    expect(SOURCE).not.toMatch(/results\??\.config\b/);
  });
});
