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
 */

export interface RuntimeConfig {
  schemaVersion: 1;
  settingsParameter: string;
  region: string;
  userPoolId: string;
  userPoolClientId: string;
  identityPoolId: string;
  apiBaseUrl: string;
  streamUrl: string;
  cognitoDomain: string;
  externalIdpName: string;
  externalIdpAutoLogin: boolean;
  cloudFrontDomain: string;
  shouldHideSignUp: boolean;
  enableQuickStartWidget: boolean;
}

/** Values that were literal `VITE_*` build variables; nothing sets them per stack. */
export const UI_CONSTANTS = {
  defaultMaxLatency: '60',
  defaultTokensByStep: '{"OCR":4000,"Classification":2000,"Extraction":8000,"Assessment":4000,"Summarization":4000,"default":4000}',
  defaultMaxTokensPerRequest: '4000',
  bdaTokensPerPage: '2000',
} as const;

const REQUIRED_STRINGS = ['settingsParameter', 'region', 'userPoolId', 'userPoolClientId', 'identityPoolId', 'apiBaseUrl'] as const;
const OPTIONAL_STRINGS = ['streamUrl', 'cognitoDomain', 'externalIdpName', 'cloudFrontDomain'] as const;
const BOOLEANS = ['externalIdpAutoLogin', 'shouldHideSignUp', 'enableQuickStartWidget'] as const;

let loaded: RuntimeConfig | undefined;

const asBool = (v: unknown, fallback: boolean): boolean => {
  if (v === undefined || v === null || v === '') return fallback;
  return v === true || v === 'true';
};

/** The `.env`-derived config used by `npm run dev` and by vitest. */
export const configFromEnv = (): RuntimeConfig => {
  const env = import.meta.env as Record<string, string | boolean | undefined>;
  const s = (k: string): string => (typeof env[k] === 'string' ? (env[k] as string) : '');
  return {
    schemaVersion: 1,
    settingsParameter: s('VITE_SETTINGS_PARAMETER'),
    region: s('VITE_AWS_REGION'),
    userPoolId: s('VITE_USER_POOL_ID'),
    userPoolClientId: s('VITE_USER_POOL_CLIENT_ID'),
    identityPoolId: s('VITE_IDENTITY_POOL_ID'),
    apiBaseUrl: s('VITE_API_BASE_URL'),
    streamUrl: s('VITE_STREAM_URL'),
    cognitoDomain: s('VITE_COGNITO_DOMAIN'),
    externalIdpName: s('VITE_EXTERNAL_IDP_NAME'),
    externalIdpAutoLogin: asBool(env.VITE_EXTERNAL_IDP_AUTO_LOGIN, false),
    cloudFrontDomain: s('VITE_CLOUDFRONT_DOMAIN'),
    shouldHideSignUp: asBool(env.VITE_SHOULD_HIDE_SIGN_UP, true),
    enableQuickStartWidget: asBool(env.VITE_ENABLE_QUICK_START_WIDGET, true),
  };
};

/** Validates the parsed file; throws naming the first bad field. */
export const validateRuntimeConfig = (raw: unknown): RuntimeConfig => {
  if (!raw || typeof raw !== 'object') throw new Error('runtime-config.json is not an object');
  const o = raw as Record<string, unknown>;
  if (o.schemaVersion !== 1) throw new Error(`runtime-config.json schemaVersion ${String(o.schemaVersion)} is not supported`);
  for (const k of REQUIRED_STRINGS) {
    if (typeof o[k] !== 'string' || !(o[k] as string)) throw new Error(`runtime-config.json: ${k} is missing`);
  }
  for (const k of OPTIONAL_STRINGS) {
    if (o[k] !== undefined && typeof o[k] !== 'string') throw new Error(`runtime-config.json: ${k} must be a string`);
  }
  for (const k of BOOLEANS) {
    if (o[k] !== undefined && typeof o[k] !== 'boolean') throw new Error(`runtime-config.json: ${k} must be a boolean`);
  }
  return {
    schemaVersion: 1,
    settingsParameter: o.settingsParameter as string,
    region: o.region as string,
    userPoolId: o.userPoolId as string,
    userPoolClientId: o.userPoolClientId as string,
    identityPoolId: o.identityPoolId as string,
    apiBaseUrl: o.apiBaseUrl as string,
    streamUrl: (o.streamUrl as string) ?? '',
    cognitoDomain: (o.cognitoDomain as string) ?? '',
    externalIdpName: (o.externalIdpName as string) ?? '',
    externalIdpAutoLogin: asBool(o.externalIdpAutoLogin, false),
    cloudFrontDomain: (o.cloudFrontDomain as string) ?? '',
    shouldHideSignUp: asBool(o.shouldHideSignUp, true),
    enableQuickStartWidget: asBool(o.enableQuickStartWidget, true),
  };
};

/**
 * Fetches and validates `./runtime-config.json` (relative, so it resolves under
 * `/` on CloudFront and `/api/` on API Gateway hosting). In development, a
 * missing file falls back to `src/ui/.env`.
 */
export const loadRuntimeConfig = async (): Promise<RuntimeConfig> => {
  if (loaded) return loaded;
  try {
    const response = await fetch('./runtime-config.json', { cache: 'no-store', credentials: 'same-origin' });
    if (!response.ok) throw new Error(`runtime-config.json: HTTP ${response.status}`);
    loaded = validateRuntimeConfig(await response.json());
  } catch (err) {
    if (!import.meta.env.DEV) throw err;
    loaded = configFromEnv();
  }
  return loaded;
};

/** The loaded config. Outside a production build, falls back to the environment. */
export const getRuntimeConfig = (): RuntimeConfig => {
  if (loaded) return loaded;
  if (import.meta.env.DEV || import.meta.env.MODE === 'test') return configFromEnv();
  throw new Error('getRuntimeConfig() called before loadRuntimeConfig() resolved');
};
