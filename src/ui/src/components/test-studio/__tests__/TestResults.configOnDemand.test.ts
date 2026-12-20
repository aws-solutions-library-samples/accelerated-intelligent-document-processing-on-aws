// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The results page fetches a run's captured configuration only when it exports
 * it (#2701). `getTestRun` leaves the configuration out unless its
 * `includeConfig` argument is `true`, because on a profile with one class per
 * document it is most of the reply and the reply's size limit is what bounds the
 * per-field detail the page can show.
 *
 * `fetchRunConfig` is driven through the REAL `createRestClient` (via the
 * client shim) with only `fetch`, the token and the base URL stubbed, because
 * the REST transport sends the call's `variables` and never a literal argument
 * written in the operation document, so `includeConfig` has to arrive as a
 * variable or the export silently finds no configuration. `loadRunConfig` and
 * `configForRun` are what the page holds the fetched configuration with, keyed
 * by run so one run's configuration is never exported under another's id.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../../aws-exports', () => ({ apiBaseUrl: 'https://api.example.test' }));
vi.mock('../../../api/auth-session', () => ({
  fetchSharedAuthSession: async () => ({ tokens: { idToken: { toString: () => 'id-token' } } }),
}));

import { getTestRun } from '../../../graphql/generated';
import { configForRun, fetchRunConfig, loadRunConfig } from '../runConfigExport';

const SOURCE = readFileSync(join(__dirname, '..', 'TestResults.tsx'), 'utf-8');
const CONFIG = { Config: { classes: [{ $id: 'W2' }] } };

function serve(body: unknown, status = 200) {
  const calls: Array<{ field: string; args: Record<string, unknown> }> = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init?: { body?: string }) => {
      calls.push({ field: String(url).split('/op/')[1], args: JSON.parse(init?.body ?? '{}').arguments });
      return new Response(JSON.stringify(body), { status });
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('fetchRunConfig', () => {
  it('sends includeConfig to getTestRun and returns the config from the reply', async () => {
    const calls = serve({ testRunId: 'run-1', config: CONFIG });

    expect(await fetchRunConfig('run-1')).toEqual(CONFIG);
    expect(calls).toEqual([{ field: 'getTestRun', args: { testRunId: 'run-1', includeConfig: true } }]);
  });

  it('returns null for a run whose reply carries no configuration', async () => {
    serve({ testRunId: 'run-1', config: null });
    expect(await fetchRunConfig('run-1')).toBeNull();
  });
});

describe('loadRunConfig', () => {
  it('fetches and keys the configuration by the run it belongs to', async () => {
    const fetchConfig = vi.fn(async () => CONFIG);

    const loaded = await loadRunConfig(null, 'run-1', fetchConfig);

    expect(loaded).toEqual({ runConfig: { testRunId: 'run-1', config: CONFIG } });
    expect(fetchConfig).toHaveBeenCalledWith('run-1');
  });

  it('reuses the configuration it holds for the same run without fetching', async () => {
    const held = { testRunId: 'run-1', config: CONFIG };
    const fetchConfig = vi.fn(async () => ({ other: true }));

    expect((await loadRunConfig(held, 'run-1', fetchConfig)).runConfig).toBe(held);
    expect(fetchConfig).not.toHaveBeenCalled();
  });

  it("fetches again rather than reuse another run's configuration", async () => {
    const fetchConfig = vi.fn(async () => ({ Config: { b: 1 } }));

    const loaded = await loadRunConfig({ testRunId: 'run-a', config: CONFIG }, 'run-b', fetchConfig);

    expect(loaded).toEqual({ runConfig: { testRunId: 'run-b', config: { Config: { b: 1 } } } });
  });

  it('says, rather than throws, that the run has no configuration', async () => {
    expect(await loadRunConfig(null, 'run-1', async () => null)).toEqual({ problem: 'noConfig' });
  });

  it.each([{}, '{}', { Config: {} }, '{"Config": {}}'])(
    'reads the empty configuration the resolver returns for a run that captured none (%j) as none',
    async (empty) => {
      expect(await loadRunConfig(null, 'run-1', async () => empty)).toEqual({ problem: 'noConfig' });
    },
  );

  it('keeps a configuration sent as a string', async () => {
    const sent = JSON.stringify(CONFIG);
    expect(await loadRunConfig(null, 'run-1', async () => sent)).toEqual({ runConfig: { testRunId: 'run-1', config: sent } });
  });

  it('says, rather than throws, that the fetch failed, so the page can tell the two apart', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(
      await loadRunConfig(null, 'run-1', async () => {
        throw new Error('network');
      }),
    ).toEqual({ problem: 'fetchFailed' });
  });

  it('reports a failed fetch through the REAL client as a failure, not as a run with no configuration', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    serve({ errors: [{ message: 'boom' }] }, 500);
    expect(await loadRunConfig(null, 'run-1', fetchRunConfig)).toEqual({ problem: 'fetchFailed' });
  });
});

describe('configForRun', () => {
  it('is the held configuration only for its own run', () => {
    const held = { testRunId: 'run-a', config: CONFIG };
    expect(configForRun(held, 'run-a')).toBe(CONFIG);
    expect(configForRun(held, 'run-b')).toBeNull();
    expect(configForRun(null, 'run-a')).toBeNull();
  });
});

describe('TestResults', () => {
  it('does not ask for the configuration when loading the results', () => {
    expect(getTestRun).not.toMatch(/includeConfig/);
    expect(getTestRun).not.toMatch(/^\s*config\s*$/m);
  });

  it('exports only the configuration it fetched for the run shown', () => {
    // Read rather than rendered, as in the other TestResults tests: the page's
    // render needs the GraphQL client, settings and several parsed AWSJSON blobs.
    expect(SOURCE).toMatch(/loadRunConfig\(runConfig, runId, fetchRunConfig\)/);
    expect(SOURCE).toMatch(/setRunConfig\(loaded\.runConfig\)/);
    // A fetch that finishes after the page moved to another run opens nothing.
    expect(SOURCE).toMatch(/if \(shownRunId\.current !== runId\) return;/);
    expect(SOURCE).toMatch(/shownRunId\.current = testRunId;/);
    expect(SOURCE).toMatch(/getMergedConfig\(configForRun\(runConfig, results\?\.testRunId\)\)/);
    expect(SOURCE).not.toMatch(/results\??\.config\b/);
  });

  it('shows on the page why the export did not open', () => {
    // Read, as above. The alert itself is rendered in RunConfigExportAlert.test.tsx;
    // this pins that the page hands it the problem loadRunConfig reported and clears it.
    expect(SOURCE).toMatch(/setConfigProblem\(loaded\.problem\)/);
    expect(SOURCE).toMatch(/<RunConfigExportAlert problem=\{configProblem\} onDismiss=\{\(\) => setConfigProblem\(null\)\} \/>/);
  });
});
