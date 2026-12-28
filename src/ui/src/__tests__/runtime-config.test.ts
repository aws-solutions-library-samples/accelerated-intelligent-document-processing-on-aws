// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { BOOLEAN_FIELDS, STRING_FIELDS, URL_FIELDS, runtimeConfigFromEnv } from '../../scripts/write-runtime-config.mjs';
import type * as RuntimeConfigModule from '../runtime-config';
import { RUNTIME_CONFIG_KEYS, RuntimeConfigError, validateRuntimeConfig, type RuntimeConfig } from '../runtime-config';

const UI_SRC = join(__dirname, '..');

/** A file the template could write: every key, plausible values. */
const valid = (): RuntimeConfig => ({
  schemaVersion: 1,
  settingsParameter: 'IDP-SettingsParameter-abc',
  region: 'us-west-2',
  userPoolId: 'us-west-2_EXAMPLE1',
  userPoolClientId: 'exampleclientid',
  identityPoolId: 'us-west-2:00000000-0000-0000-0000-000000000000',
  apiBaseUrl: 'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api',
  streamUrl: 'https://example.lambda-url.us-west-2.on.aws/',
  cognitoDomain: '',
  externalIdpName: '',
  externalIdpAutoLogin: false,
  cloudFrontDomain: 'https://d111111abcdef8.cloudfront.net/',
  shouldHideSignUp: true,
  enableQuickStartWidget: true,
});

const problemOf = (raw: unknown): unknown => {
  try {
    validateRuntimeConfig(raw);
  } catch (err) {
    if (err instanceof RuntimeConfigError) return err.problem;
    throw err;
  }
  throw new Error('validateRuntimeConfig accepted the input');
};

describe('validateRuntimeConfig', () => {
  it('accepts a complete file and returns exactly the known keys', () => {
    const config = validateRuntimeConfig({ ...valid(), futureField: 'ignored' });
    expect(config).toEqual(valid());
    expect(Object.keys(config).sort()).toEqual([...RUNTIME_CONFIG_KEYS].sort());
  });

  it('accepts empty optional strings', () => {
    expect(() =>
      validateRuntimeConfig({ ...valid(), streamUrl: '', cloudFrontDomain: '', cognitoDomain: '', externalIdpName: '' }),
    ).not.toThrow();
  });

  it.each([null, [], 'text', 42])('refuses %j as not an object', (raw) => {
    expect(problemOf(raw)).toEqual({ kind: 'notObject' });
  });

  it.each([
    [undefined, 'undefined'],
    [2, '2'],
    ['1', '"1"'],
  ])('refuses schemaVersion %j', (schemaVersion, found) => {
    expect(problemOf({ ...valid(), schemaVersion })).toEqual({ kind: 'schemaVersion', found });
  });

  it.each(['settingsParameter', 'region', 'userPoolId', 'userPoolClientId', 'identityPoolId', 'apiBaseUrl'])(
    'refuses a missing or empty %s',
    (field) => {
      const absent: Record<string, unknown> = { ...valid() };
      delete absent[field];
      expect(problemOf(absent)).toEqual({ kind: 'missing', field });
      if (field !== 'apiBaseUrl') expect(problemOf({ ...valid(), [field]: '' })).toEqual({ kind: 'missing', field });
    },
  );

  it('refuses a key that is absent even when it may be empty', () => {
    const absent: Record<string, unknown> = { ...valid() };
    delete absent.streamUrl;
    expect(problemOf(absent)).toEqual({ kind: 'missing', field: 'streamUrl' });
  });

  it.each([
    ['shouldHideSignUp', 'true', 'boolean'],
    ['enableQuickStartWidget', 1, 'boolean'],
    ['userPoolId', 7, 'string'],
    ['apiBaseUrl', '/api', 'url'],
    ['apiBaseUrl', 'javascript:alert(1)', 'url'],
    ['streamUrl', 'ftp://example.com/', 'url'],
    ['cloudFrontDomain', 'd111111abcdef8.cloudfront.net', 'url'],
  ])('refuses %s = %j (expects %s)', (field, value, expected) => {
    expect(problemOf({ ...valid(), [field]: value })).toEqual({ kind: 'wrongType', field, expected });
  });
});

describe('loadRuntimeConfig and getRuntimeConfig', () => {
  let rc: typeof RuntimeConfigModule;
  const fetchMock = vi.fn();

  const respond = (status: number, body: unknown): void => {
    fetchMock.mockResolvedValue(
      new Response(typeof body === 'string' ? body : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }),
    );
  };

  const asProduction = (): void => {
    vi.stubEnv('DEV', false);
    vi.stubEnv('PROD', true);
    vi.stubEnv('MODE', 'production');
  };

  beforeEach(async () => {
    vi.resetModules();
    fetchMock.mockReset();
    vi.stubGlobal('fetch', fetchMock);
    rc = await import('../runtime-config');
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it('fetches ./runtime-config.json uncached, once, and serves it from then on', async () => {
    respond(200, valid());
    const [a, b] = await Promise.all([rc.loadRuntimeConfig(), rc.loadRuntimeConfig()]);
    expect(a).toEqual(valid());
    expect(b).toBe(a);
    expect(await rc.loadRuntimeConfig()).toBe(a);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith('./runtime-config.json', expect.objectContaining({ cache: 'no-store' }));
    expect(rc.getRuntimeConfig()).toBe(a);
  });

  it('in a production build, throws from getRuntimeConfig before the load', () => {
    asProduction();
    expect(() => rc.getRuntimeConfig()).toThrow(/before loadRuntimeConfig/);
  });

  it.each([
    [403, { kind: 'unreachable', status: 403 }],
    [404, { kind: 'unreachable', status: 404 }],
  ])('in a production build, refuses HTTP %i', async (status, problem) => {
    asProduction();
    respond(status, 'Not Found');
    await expect(rc.loadRuntimeConfig()).rejects.toMatchObject({ problem });
  });

  it('in a production build, refuses a body that is not JSON and does not use the environment', async () => {
    asProduction();
    vi.stubEnv('VITE_USER_POOL_ID', 'from-env');
    respond(200, '<!doctype html><html></html>');
    await expect(rc.loadRuntimeConfig()).rejects.toMatchObject({ problem: { kind: 'notJson' } });
  });

  it('reports a network failure as unreachable with no status', async () => {
    asProduction();
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    await expect(rc.loadRuntimeConfig()).rejects.toMatchObject({ problem: { kind: 'unreachable' } });
  });

  it('retries after a failed load', async () => {
    asProduction();
    respond(503, 'busy');
    await expect(rc.loadRuntimeConfig()).rejects.toBeInstanceOf(rc.RuntimeConfigError);
    respond(200, valid());
    await expect(rc.loadRuntimeConfig()).resolves.toEqual(valid());
  });

  it('in development, falls back to the environment when the file is absent', async () => {
    vi.stubEnv('VITE_USER_POOL_ID', 'us-west-2_DEVPOOL');
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'false');
    respond(404, 'Not Found');
    const config = await rc.loadRuntimeConfig();
    expect(config.userPoolId).toBe('us-west-2_DEVPOOL');
    expect(config.enableQuickStartWidget).toBe(false);
  });

  it('in development, falls back when the dev server answers with index.html', async () => {
    vi.stubEnv('VITE_AWS_REGION', 'eu-central-1');
    respond(200, '<!doctype html><html></html>');
    expect((await rc.loadRuntimeConfig()).region).toBe('eu-central-1');
  });

  it('in development, still refuses a file that is present but invalid', async () => {
    respond(200, { ...valid(), schemaVersion: 9 });
    await expect(rc.loadRuntimeConfig()).rejects.toMatchObject({ problem: { kind: 'schemaVersion', found: '9' } });
  });

  it('before a load in development, reads the environment on every call', () => {
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'false');
    expect(rc.getRuntimeConfig().enableQuickStartWidget).toBe(false);
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'true');
    expect(rc.getRuntimeConfig().enableQuickStartWidget).toBe(true);
  });

  it('reads the same environment variables as the CodeBuild writer', () => {
    const env: Record<string, string> = {};
    for (const [field, name] of Object.entries(STRING_FIELDS))
      env[name] = URL_FIELDS.includes(field) ? `https://${field.toLowerCase()}.example.com/` : `value-of-${name}`;
    for (const [name, fallback] of Object.values(BOOLEAN_FIELDS)) env[name] = String(!fallback);
    for (const [name, value] of Object.entries(env)) vi.stubEnv(name, value);
    expect(rc.getRuntimeConfig()).toEqual(runtimeConfigFromEnv(env));
  });
});

describe('write-runtime-config.mjs', () => {
  /** A VITE_* environment for a stack with no external IdP, as the UX harnesses' .env.production.local holds it. */
  const codeBuildEnv = (): Record<string, string> => ({
    VITE_SETTINGS_PARAMETER: 'IDP-SettingsParameter-abc',
    VITE_USER_POOL_ID: 'us-west-2_EXAMPLE1',
    VITE_USER_POOL_CLIENT_ID: 'exampleclientid',
    VITE_IDENTITY_POOL_ID: 'us-west-2:00000000-0000-0000-0000-000000000000',
    VITE_API_BASE_URL: 'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api',
    VITE_STREAM_URL: '',
    VITE_AWS_REGION: 'us-west-2',
    VITE_ENABLE_QUICK_START_WIDGET: 'true',
    VITE_SHOULD_HIDE_SIGN_UP: 'true',
    VITE_COGNITO_DOMAIN: '',
    VITE_EXTERNAL_IDP_NAME: '',
    VITE_EXTERNAL_IDP_AUTO_LOGIN: 'false',
    VITE_CLOUDFRONT_DOMAIN: 'https://abcdefghij.execute-api.us-west-2.amazonaws.com/api/',
    VITE_DEFAULT_MAX_LATENCY: '60',
  });

  it('writes a file the browser accepts, with every key', () => {
    const written = runtimeConfigFromEnv(codeBuildEnv());
    expect(Object.keys(written).sort()).toEqual([...RUNTIME_CONFIG_KEYS].sort());
    expect(validateRuntimeConfig(JSON.parse(JSON.stringify(written)))).toEqual(written);
  });

  it('writes booleans, not strings', () => {
    const written = runtimeConfigFromEnv({ ...codeBuildEnv(), VITE_SHOULD_HIDE_SIGN_UP: 'false', VITE_EXTERNAL_IDP_AUTO_LOGIN: 'true' });
    expect(written.shouldHideSignUp).toBe(false);
    expect(written.externalIdpAutoLogin).toBe(true);
    expect(written.enableQuickStartWidget).toBe(true);
  });

  it('refuses a missing required value, so the build fails instead of deploying a broken UI', () => {
    const env = codeBuildEnv();
    delete env.VITE_USER_POOL_ID;
    expect(() => runtimeConfigFromEnv(env)).toThrow(/VITE_USER_POOL_ID/);
  });

  it('refuses a flag that is neither true nor false', () => {
    expect(() => runtimeConfigFromEnv({ ...codeBuildEnv(), VITE_ENABLE_QUICK_START_WIDGET: 'yes' })).toThrow(
      /VITE_ENABLE_QUICK_START_WIDGET/,
    );
  });

  it.each([
    ['VITE_API_BASE_URL', '/api'],
    ['VITE_STREAM_URL', 'not a url'],
    ['VITE_CLOUDFRONT_DOMAIN', 'd111111abcdef8.cloudfront.net'],
  ])('refuses %s = %j, which the browser would refuse', (name, value) => {
    const env = { ...codeBuildEnv(), [name]: value };
    expect(() => runtimeConfigFromEnv(env)).toThrow(new RegExp(name));
  });
});

describe('stack values reach the UI only through runtime-config.ts', () => {
  const sourceFiles = (dir: string): string[] =>
    readdirSync(dir).flatMap((entry) => {
      const full = join(dir, entry);
      if (statSync(full).isDirectory()) return entry === '__tests__' ? [] : sourceFiles(full);
      return /\.(tsx?|jsx?)$/.test(entry) && !/\.(test|spec)\.[jt]sx?$/.test(entry) && !entry.endsWith('.d.ts') ? [full] : [];
    });
  const files = sourceFiles(UI_SRC).filter((file) => relative(UI_SRC, file) !== 'setupTests.ts');

  it('finds the source files', () => {
    expect(files.length).toBeGreaterThan(100);
  });

  // A production build replaces each `import.meta.env.VITE_X` with the value in the
  // build's environment, which in the stack's CodeBuild project is the stack's own. Only
  // runtime-config.ts may read one, behind its development-only branch.
  it('no other module reads a VITE_ variable', () => {
    const readers = files.filter(
      (file) => relative(UI_SRC, file) !== 'runtime-config.ts' && /import\.meta\.env\.VITE_/.test(readFileSync(file, 'utf8')),
    );
    expect(readers.map((file) => relative(UI_SRC, file).split(sep).join('/'))).toEqual([]);
  });

  // `import.meta.env` used as a whole object is inlined by Vite with every VITE_ value.
  it('no module uses import.meta.env as a whole object', () => {
    const users = files.filter((file) => /import\.meta\.env(?![.\w])/.test(readFileSync(file, 'utf8')));
    expect(users.map((file) => relative(UI_SRC, file).split(sep).join('/'))).toEqual([]);
  });
});
