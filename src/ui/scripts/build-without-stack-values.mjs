#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// The production build, run with a recognisable fake value in every VITE_*
// variable the UI has ever read, then failed if any of them reached build/.
//
//   node scripts/build-without-stack-values.mjs
//
// The web UI reads its stack values from runtime-config.json at load time; the
// only code that reads VITE_* variables is the development fallback in
// src/runtime-config.ts, which a production build must drop. If that guard
// breaks, Vite inlines whatever the build environment holds, which in the
// stack's UI build is the stack's own values, and the bundle stops being the
// same for every stack. Nothing else would notice. `make ui-build-only` (run by
// `make lint-cicd` in both CIs) builds through this script.
import { spawnSync } from 'node:child_process';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';

import { BOOLEAN_FIELDS, STRING_FIELDS } from './write-runtime-config.mjs';

const MARKER = 'zzstackvaluemarker';

/** Each string variable gets a distinct marker; the flags get values unlike their defaults. */
export const sentinelEnv = () => {
  const env = {};
  for (const name of Object.values(STRING_FIELDS)) env[name] = `https://${MARKER}-${name.toLowerCase().replace(/_/g, '-')}.example.com/`;
  for (const [name] of Object.values(BOOLEAN_FIELDS)) env[name] = 'true';
  return env;
};

const files = (dir) =>
  readdirSync(dir).flatMap((entry) => {
    const full = join(dir, entry);
    return statSync(full).isDirectory() ? files(full) : [full];
  });

const main = () => {
  const built = spawnSync(process.execPath, ['--max-old-space-size=4096', './node_modules/.bin/vite', 'build'], {
    stdio: 'inherit',
    env: { ...process.env, ...sentinelEnv() },
  });
  if (built.status !== 0) process.exit(built.status ?? 1);
  const leaks = files('build').filter((file) => readFileSync(file).includes(MARKER));
  if (leaks.length) {
    console.error(`build-without-stack-values: a VITE_ value from the build environment reached the bundle in:`);
    for (const file of leaks) console.error(`  ${relative('.', file)}`);
    console.error('Only the development fallback in src/runtime-config.ts may read VITE_ variables, behind import.meta.env.DEV.');
    process.exit(1);
  }
  console.log('build-without-stack-values: no VITE_ value from the build environment is in build/');
};

main();
