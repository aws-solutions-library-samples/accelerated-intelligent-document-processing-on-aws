#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// Writes the web UI's runtime-config.json from a VITE_* environment, for a build
// served outside a stack (the MR UX test and the local Docker runner, through
// `npm run runtime-config:local`, which reads .env.production.local):
//
//   node scripts/write-runtime-config.mjs build/runtime-config.json
//
// A deployed stack does not use it: WebUIDeployment writes the file from the
// stack's values (src/lambda/webui_deployer/index.py), with the same keys and
// rules, which scripts/tests/test_webui_deployer_template.py compares.
//
// The field list and the reader are in src/runtime-config.ts, which validates
// the file in the browser; src/__tests__/runtime-config.test.ts runs this
// writer's output through that validator, so the two cannot drift apart.
import { writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

/** Each string field and the environment variable it comes from. */
export const STRING_FIELDS = {
  settingsParameter: 'VITE_SETTINGS_PARAMETER',
  region: 'VITE_AWS_REGION',
  userPoolId: 'VITE_USER_POOL_ID',
  userPoolClientId: 'VITE_USER_POOL_CLIENT_ID',
  identityPoolId: 'VITE_IDENTITY_POOL_ID',
  apiBaseUrl: 'VITE_API_BASE_URL',
  streamUrl: 'VITE_STREAM_URL',
  cognitoDomain: 'VITE_COGNITO_DOMAIN',
  externalIdpName: 'VITE_EXTERNAL_IDP_NAME',
  cloudFrontDomain: 'VITE_CLOUDFRONT_DOMAIN',
};

/** Each boolean field, its environment variable, and its value when that is unset. */
export const BOOLEAN_FIELDS = {
  externalIdpAutoLogin: ['VITE_EXTERNAL_IDP_AUTO_LOGIN', false],
  shouldHideSignUp: ['VITE_SHOULD_HIDE_SIGN_UP', true],
  enableQuickStartWidget: ['VITE_ENABLE_QUICK_START_WIDGET', true],
};

/** Fields the browser refuses when empty; the writer refuses them first, so the build fails. */
export const REQUIRED_FIELDS = ['settingsParameter', 'region', 'userPoolId', 'userPoolClientId', 'identityPoolId', 'apiBaseUrl'];

/** Fields that hold a URL; only `apiBaseUrl` may not be empty. */
export const URL_FIELDS = ['apiBaseUrl', 'streamUrl', 'cloudFrontDomain'];

const isAbsoluteHttpUrl = (value) => {
  try {
    const url = new URL(value);
    return url.protocol === 'https:' || url.protocol === 'http:';
  } catch {
    return false;
  }
};

const toBool = (value, fallback) => {
  if (value === undefined || value === '') return fallback;
  if (value === 'true') return true;
  if (value === 'false') return false;
  throw new Error(`expected "true" or "false", got ${JSON.stringify(value)}`);
};

/** The runtime config for `env` (a `process.env`-shaped object). Throws on a missing required value. */
export const runtimeConfigFromEnv = (env) => {
  const config = { schemaVersion: 1 };
  for (const [field, name] of Object.entries(STRING_FIELDS)) config[field] = env[name] ?? '';
  for (const [field, [name, fallback]] of Object.entries(BOOLEAN_FIELDS)) {
    try {
      config[field] = toBool(env[name], fallback);
    } catch (err) {
      throw new Error(`${name}: ${err.message}`);
    }
  }
  const missing = REQUIRED_FIELDS.filter((field) => !config[field]).map((field) => STRING_FIELDS[field]);
  if (missing.length) throw new Error(`not set: ${missing.join(', ')}`);
  // The same URL rule the browser applies, so a bad value fails the build instead.
  for (const field of URL_FIELDS) {
    const value = config[field];
    if (value === '' && field !== 'apiBaseUrl') continue;
    if (!isAbsoluteHttpUrl(value)) throw new Error(`${STRING_FIELDS[field]}: not an absolute http or https URL: ${JSON.stringify(value)}`);
  }
  return config;
};

const main = () => {
  const target = process.argv[2];
  if (!target) {
    console.error('usage: node scripts/write-runtime-config.mjs <output path>');
    process.exit(2);
  }
  let config;
  try {
    config = runtimeConfigFromEnv(process.env);
  } catch (err) {
    console.error(`write-runtime-config: ${err.message}`);
    process.exit(1);
  }
  writeFileSync(target, `${JSON.stringify(config, null, 2)}\n`);
  console.log(`write-runtime-config: wrote ${Object.keys(config).length} keys to ${target}`);
};

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) main();
