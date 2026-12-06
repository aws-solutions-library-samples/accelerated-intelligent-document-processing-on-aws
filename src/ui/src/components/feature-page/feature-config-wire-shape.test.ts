// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Extensions read `getConfigVersion` through the host's REST client
 * (`window.IdpFeatureHost.generateClient`), and over that transport `Custom` and
 * `Default` arrive as JSON objects: the configuration resolver returns Python
 * dicts (`handle_get_configuration` in
 * nested/api-resolvers/src/lambda/configuration_resolver/index.py), the dispatcher
 * serialises the whole result once, and `api/rest-client.ts` hands the parsed body
 * back unchanged. Host tests that mock `Custom` as `JSON.stringify(...)` hide that.
 *
 * These tests drive each extension's own host client through the REAL
 * `createRestClient`, with only `fetch`, the token and the base URL stubbed, so
 * the payload is the dispatcher's response body rather than a hand-built
 * `{ data }` object. Extension UIs have no test runner of their own.
 */

import { resolve } from 'node:path';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../aws-exports', () => ({ apiBaseUrl: 'https://api.example.test' }));
vi.mock('../../api/auth-session', () => ({
  fetchSharedAuthSession: async () => ({ tokens: { idToken: { toString: () => 'id-token' } } }),
}));

import { createRestClient } from '../../api/rest-client';

/**
 * The extensions are imported by a path built at run time, not by a static
 * import. The deployed stack builds the web UI from `src/ui` alone
 * (`UICodeBuildProject` in template.yaml), and its `npm run build` lints and
 * type-checks this file too, so a static import of a module outside `src/ui`
 * fails that build with "Unable to resolve path to module".
 */
const FEATURE_PLATFORM = resolve(__dirname, '../../../../../feature-platform');
// Vite serves a file outside the project root under `/@fs/<absolute path>`.
const extension = (path: string) => `/@fs/${resolve(FEATURE_PLATFORM, path).replace(/\\/g, '/').replace(/^\//, '')}`;

let getConfig: (versionName: string) => Promise<Record<string, unknown>>;
let getPolicyClasses: (versionName: string) => Promise<unknown[]>;

beforeAll(async () => {
  ({ getConfig } = await import(/* @vite-ignore */ extension('pii-anonymizer/feature-ui/src/hostGraphql.ts')));
  ({ getPolicyClasses } = await import(/* @vite-ignore */ extension('sample-health-insurance-review/feature-ui/src/hostGraphql.ts')));
});

type Body = Record<string, unknown>;

/** Respond to every POST /op/<field> with `bodies[field]`, serialised once. */
function serve(bodies: Record<string, Body>) {
  const calls: Array<{ field: string; args: unknown }> = [];
  const fetchMock = vi.fn(async (url: string, init?: { body?: string }) => {
    const field = String(url).split('/op/')[1];
    calls.push({ field, args: JSON.parse(init?.body ?? '{}').arguments });
    return new Response(JSON.stringify(bodies[field] ?? {}), { status: 200 });
  });
  vi.stubGlobal('fetch', fetchMock);
  return calls;
}

beforeEach(() => {
  (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost = {
    generateClient: createRestClient,
  };
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const DEFAULT = {
  classes: [{ $id: 'Payslip' }],
  extraction: { model: 'default-model' },
  ocr: { backend: 'textract' },
};

describe('pii-anonymizer getConfig (Config Pairing base read)', () => {
  it('reads a non-default base whose Custom and Default arrive as objects', async () => {
    const custom = { classes: [{ $id: 'W2' }], extraction: { model: 'base-model' } };
    const calls = serve({ getConfigVersion: { success: true, Default: DEFAULT, Custom: custom } });

    const config = await getConfig('my-base');

    expect(calls).toEqual([{ field: 'getConfigVersion', args: { versionName: 'my-base' } }]);
    expect(config).toEqual({ ...DEFAULT, ...custom });
    expect(config.classes).toEqual([{ $id: 'W2' }]);
  });

  it('still accepts the declared AWSJSON string shape', async () => {
    const custom = { extraction: { model: 'base-model' } };
    serve({
      getConfigVersion: { success: true, Default: JSON.stringify(DEFAULT), Custom: JSON.stringify(custom) },
    });

    expect(await getConfig('my-base')).toEqual({ ...DEFAULT, ...custom });
  });

  it('refuses to return an empty configuration, so a failed read cannot be saved', async () => {
    serve({ getConfigVersion: { success: true, Default: {}, Custom: {} } });

    await expect(getConfig('my-base')).rejects.toThrow(/empty configuration/);
  });

  it('refuses a value that is neither an object nor a JSON object string', async () => {
    serve({ getConfigVersion: { success: true, Default: DEFAULT, Custom: 'not json' } });

    await expect(getConfig('my-base')).rejects.toThrow(/Custom is not valid JSON/);
  });

  it('refuses a JSON string that does not hold an object', async () => {
    serve({ getConfigVersion: { success: true, Default: DEFAULT, Custom: '[1, 2]' } });

    await expect(getConfig('my-base')).rejects.toThrow(/Custom is not a configuration object/);
  });

  it('surfaces a refusal reported as success:false', async () => {
    serve({
      getConfigVersion: {
        success: false,
        error: { type: 'Unauthorized', message: "Access denied: version 'my-base' is not in your allowed scope" },
      },
    });

    await expect(getConfig('my-base')).rejects.toThrow(/not in your allowed scope/);
  });
});

describe('sample-health-insurance-review getPolicyClasses (Rules Discovery)', () => {
  const POLICY_CLASS = {
    'x-aws-idp-policy-type': 'prior_authorization',
    description: 'Prior authorization rules',
    rule_properties: { requires_referral: { description: 'A referral is on file' } },
  };
  const EXPECTED = [
    {
      policyType: 'prior_authorization',
      description: 'Prior authorization rules',
      rules: [{ name: 'requires_referral', description: 'A referral is on file' }],
    },
  ];

  it("reads the version's policy classes when Custom arrives as an object", async () => {
    const calls = serve({
      getConfigVersion: { success: true, Default: DEFAULT, Custom: { policy_classes: [POLICY_CLASS] } },
    });

    expect(await getPolicyClasses('claims')).toEqual(EXPECTED);
    expect(calls).toEqual([{ field: 'getConfigVersion', args: { versionName: 'claims' } }]);
  });

  it('falls back to Default when Custom has no policy classes', async () => {
    serve({
      getConfigVersion: {
        success: true,
        Default: { ...DEFAULT, policy_classes: [POLICY_CLASS] },
        Custom: { extraction: { model: 'base-model' } },
      },
    });

    expect(await getPolicyClasses('claims')).toEqual(EXPECTED);
  });

  it('still accepts the declared AWSJSON string shape', async () => {
    serve({
      getConfigVersion: {
        success: true,
        Default: JSON.stringify(DEFAULT),
        Custom: JSON.stringify({ policy_classes: [POLICY_CLASS] }),
      },
    });

    expect(await getPolicyClasses('claims')).toEqual(EXPECTED);
  });

  it("treats the version's own empty list as overriding Default", async () => {
    serve({
      getConfigVersion: {
        success: true,
        Default: { ...DEFAULT, policy_classes: [POLICY_CLASS] },
        Custom: { policy_classes: [] },
      },
    });

    expect(await getPolicyClasses('claims')).toEqual([]);
  });

  it('reports a JSON string that does not hold an object', async () => {
    serve({ getConfigVersion: { success: true, Default: DEFAULT, Custom: '[1, 2]' } });

    await expect(getPolicyClasses('claims')).rejects.toThrow(/Custom is not a configuration object/);
  });

  it('reports a refusal instead of showing no policy classes', async () => {
    serve({
      getConfigVersion: {
        success: false,
        error: { type: 'Unauthorized', message: "Access denied: version 'claims' is not in your allowed scope" },
      },
    });

    await expect(getPolicyClasses('claims')).rejects.toThrow(/not in your allowed scope/);
  });

  it('reports a malformed value instead of showing no policy classes', async () => {
    serve({ getConfigVersion: { success: true, Default: DEFAULT, Custom: 'not json' } });

    await expect(getPolicyClasses('claims')).rejects.toThrow(/Custom is not valid JSON/);
  });
});
