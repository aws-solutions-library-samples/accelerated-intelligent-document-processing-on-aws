// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Stack-specific values the web UI needs, read at load time from
 * `./runtime-config.json` (written next to `index.html` by the deployment)
 * instead of being baked into the bundle at build time. The bundle is then the
 * same bytes for every stack and both hosting modes.
 *
 * `loadRuntimeConfig()` runs once, from `index.tsx`, before `./main` is
 * imported, so every module reached through `./main` may call
 * `getRuntimeConfig()` at module scope.
 *
 * Outside a production build (`npm run dev`, vitest) the values may come from
 * `src/ui/.env` instead: see `loadRuntimeConfig` and `getRuntimeConfig`. That
 * path reads each `import.meta.env.VITE_*` by name and sits behind
 * `import.meta.env.DEV`, so a production build drops it entirely and no value
 * from the build environment reaches the bundle.
 */

/** The file name, relative to `index.html`. The PWA manifest owns `manifest.json`. */
export const RUNTIME_CONFIG_FILE = 'runtime-config.json';

/** The only schema version this bundle reads. */
export const RUNTIME_CONFIG_SCHEMA_VERSION = 1;

export interface RuntimeConfig {
  schemaVersion: 1;
  /** SSM parameter holding the stack's runtime settings (read by `useParameterStore`). */
  settingsParameter: string;
  region: string;
  userPoolId: string;
  userPoolClientId: string;
  identityPoolId: string;
  /** REST API base; queries and mutations go to `${apiBaseUrl}/op/<field>`. */
  apiBaseUrl: string;
  /** Chat streaming Function URL; empty when chat falls back to REST polling. */
  streamUrl: string;
  /** Cognito hosted-UI domain (a host name); empty without an external IdP. */
  cognitoDomain: string;
  externalIdpName: string;
  externalIdpAutoLogin: boolean;
  /** OAuth redirect URL; empty means `window.location.origin + '/'`. */
  cloudFrontDomain: string;
  shouldHideSignUp: boolean;
  enableQuickStartWidget: boolean;
}

type FieldKind = 'requiredString' | 'string' | 'url' | 'optionalUrl' | 'boolean';

/**
 * Every field of the file and how it is validated. `satisfies` makes `tsc` fail when a
 * key is added to `RuntimeConfig` without a rule here, or the other way round.
 */
const FIELDS = {
  settingsParameter: 'requiredString',
  region: 'requiredString',
  userPoolId: 'requiredString',
  userPoolClientId: 'requiredString',
  identityPoolId: 'requiredString',
  apiBaseUrl: 'url',
  streamUrl: 'optionalUrl',
  cognitoDomain: 'string',
  externalIdpName: 'string',
  externalIdpAutoLogin: 'boolean',
  cloudFrontDomain: 'optionalUrl',
  shouldHideSignUp: 'boolean',
  enableQuickStartWidget: 'boolean',
} as const satisfies Record<Exclude<keyof RuntimeConfig, 'schemaVersion'>, FieldKind>;

/** Every key the file carries, in a stable order (the writer and the tests use it). */
export const RUNTIME_CONFIG_KEYS = ['schemaVersion', ...Object.keys(FIELDS)] as readonly (keyof RuntimeConfig)[];

/** Values that were literal `VITE_*` build variables; nothing sets them per stack. */
export const UI_CONSTANTS = {
  /** Capacity planning's initial maximum latency, in seconds. */
  defaultMaxLatency: '60',
  /** Tokens per model request the capacity planner assumes, by step. */
  defaultTokensByStep: {
    OCR: 4000,
    Classification: 2000,
    Extraction: 8000,
    Assessment: 4000,
    Summarization: 4000,
  } as Readonly<Record<string, number>>,
  /** Tokens per request for a step with no entry above. */
  defaultMaxTokensPerRequest: 4000,
  /** Tokens per page assumed for a Blueprint-mode document. */
  bdaTokensPerPage: 2000,
} as const;

/** Why the file could not be used; the error page renders one message per kind. */
export type RuntimeConfigProblem =
  | { kind: 'unreachable'; status?: number }
  | { kind: 'notJson' }
  | { kind: 'notObject' }
  | { kind: 'schemaVersion'; found: string }
  | { kind: 'missing'; field: string }
  | { kind: 'wrongType'; field: string; expected: 'string' | 'boolean' | 'url' };

export class RuntimeConfigError extends Error {
  readonly problem: RuntimeConfigProblem;

  constructor(problem: RuntimeConfigProblem, detail?: string) {
    super(detail ?? `${RUNTIME_CONFIG_FILE}: ${JSON.stringify(problem)}`);
    this.name = 'RuntimeConfigError';
    this.problem = problem;
  }
}

const isAbsoluteHttpUrl = (value: string): boolean => {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:';
  } catch {
    return false;
  }
};

/** Validates the parsed file; throws a `RuntimeConfigError` naming the first bad field. */
export const validateRuntimeConfig = (raw: unknown): RuntimeConfig => {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new RuntimeConfigError({ kind: 'notObject' });
  const o = raw as Record<string, unknown>;
  if (o.schemaVersion !== RUNTIME_CONFIG_SCHEMA_VERSION) {
    throw new RuntimeConfigError({ kind: 'schemaVersion', found: JSON.stringify(o.schemaVersion) ?? 'undefined' });
  }
  for (const [field, kind] of Object.entries(FIELDS) as [string, FieldKind][]) {
    const value = o[field];
    if (value === undefined || value === null) throw new RuntimeConfigError({ kind: 'missing', field });
    if (kind === 'boolean') {
      if (typeof value !== 'boolean') throw new RuntimeConfigError({ kind: 'wrongType', field, expected: 'boolean' });
      continue;
    }
    if (typeof value !== 'string') throw new RuntimeConfigError({ kind: 'wrongType', field, expected: 'string' });
    if (kind === 'requiredString' && value === '') throw new RuntimeConfigError({ kind: 'missing', field });
    if (kind === 'url' && !isAbsoluteHttpUrl(value)) throw new RuntimeConfigError({ kind: 'wrongType', field, expected: 'url' });
    if (kind === 'optionalUrl' && value !== '' && !isAbsoluteHttpUrl(value)) {
      throw new RuntimeConfigError({ kind: 'wrongType', field, expected: 'url' });
    }
  }
  // Unknown keys are ignored, so a newer deployment can add a field before the bundle reads it.
  const config = { schemaVersion: RUNTIME_CONFIG_SCHEMA_VERSION } as Record<string, unknown>;
  for (const field of Object.keys(FIELDS)) config[field] = o[field];
  return config as unknown as RuntimeConfig;
};

/** True in `npm run dev` and under vitest; a constant `false` in a production build. */
const isDevOrTest = (): boolean => import.meta.env.DEV || import.meta.env.MODE === 'test';

const envBool = (value: unknown, fallback: boolean): boolean => {
  if (value === undefined || value === null || value === '') return fallback;
  return value === true || value === 'true';
};

const envString = (value: unknown): string => (typeof value === 'string' ? value : '');

/**
 * The `.env`-derived config for `npm run dev` and vitest. Each variable is read by name
 * (never through the env object as a whole, which Vite would inline in full),
 * and every caller sits behind `isDevOrTest()`, so a production build drops this.
 */
const configFromEnv = (): RuntimeConfig => ({
  schemaVersion: 1,
  settingsParameter: envString(import.meta.env.VITE_SETTINGS_PARAMETER),
  region: envString(import.meta.env.VITE_AWS_REGION),
  userPoolId: envString(import.meta.env.VITE_USER_POOL_ID),
  userPoolClientId: envString(import.meta.env.VITE_USER_POOL_CLIENT_ID),
  identityPoolId: envString(import.meta.env.VITE_IDENTITY_POOL_ID),
  apiBaseUrl: envString(import.meta.env.VITE_API_BASE_URL),
  streamUrl: envString(import.meta.env.VITE_STREAM_URL),
  cognitoDomain: envString(import.meta.env.VITE_COGNITO_DOMAIN),
  externalIdpName: envString(import.meta.env.VITE_EXTERNAL_IDP_NAME),
  externalIdpAutoLogin: envBool(import.meta.env.VITE_EXTERNAL_IDP_AUTO_LOGIN, false),
  cloudFrontDomain: envString(import.meta.env.VITE_CLOUDFRONT_DOMAIN),
  shouldHideSignUp: envBool(import.meta.env.VITE_SHOULD_HIDE_SIGN_UP, true),
  enableQuickStartWidget: envBool(import.meta.env.VITE_ENABLE_QUICK_START_WIDGET, true),
});

let loaded: RuntimeConfig | undefined;
let inFlight: Promise<RuntimeConfig> | undefined;

const fetchRuntimeConfig = async (): Promise<RuntimeConfig> => {
  let response: Response;
  try {
    // Relative, so it resolves under `/` on CloudFront and `/api/` on API Gateway hosting.
    response = await fetch(`./${RUNTIME_CONFIG_FILE}`, { cache: 'no-store', credentials: 'same-origin' });
  } catch (err) {
    throw new RuntimeConfigError({ kind: 'unreachable' }, `${RUNTIME_CONFIG_FILE}: ${String(err)}`);
  }
  if (!response.ok) {
    throw new RuntimeConfigError({ kind: 'unreachable', status: response.status }, `${RUNTIME_CONFIG_FILE}: HTTP ${response.status}`);
  }
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new RuntimeConfigError({ kind: 'notJson' });
  }
  return validateRuntimeConfig(body);
};

/**
 * Fetches and validates `./runtime-config.json`, once; later calls return the same
 * result. In development, a file that is absent (or answered by the dev server's
 * `index.html` fallback, which is not JSON) falls back to `src/ui/.env`; a file that is
 * present but invalid still fails, so a broken local file is not silently ignored.
 */
export const loadRuntimeConfig = (): Promise<RuntimeConfig> => {
  if (loaded) return Promise.resolve(loaded);
  if (!inFlight) {
    inFlight = fetchRuntimeConfig()
      .catch((err: unknown) => {
        const absent = err instanceof RuntimeConfigError && (err.problem.kind === 'unreachable' || err.problem.kind === 'notJson');
        if (isDevOrTest() && absent) return configFromEnv();
        throw err;
      })
      .then((config) => {
        loaded = config;
        return config;
      })
      .finally(() => {
        inFlight = undefined;
      });
  }
  return inFlight;
};

/**
 * The loaded config. In a production build it throws before `loadRuntimeConfig()` has
 * resolved. Outside one (dev server, vitest) and before a load, it derives the config from
 * the environment on every call, so tests that `vi.stubEnv` a `VITE_*` value see it.
 */
export const getRuntimeConfig = (): RuntimeConfig => {
  if (loaded) return loaded;
  if (isDevOrTest()) return configFromEnv();
  throw new Error('getRuntimeConfig() called before loadRuntimeConfig() resolved');
};
