// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Types of ./write-runtime-config.mjs for the TypeScript callers (the Vitest suite).

/** Each string field of runtime-config.json and the environment variable it comes from. */
export const STRING_FIELDS: Readonly<Record<string, string>>;
/** Each boolean field, its environment variable, and its value when that is unset. */
export const BOOLEAN_FIELDS: Readonly<Record<string, readonly [string, boolean]>>;
/** Fields the writer refuses when empty. */
export const REQUIRED_FIELDS: readonly string[];
/** The runtime config for `env`; throws on a missing required value or a non-boolean flag. */
export function runtimeConfigFromEnv(env: Readonly<Record<string, string | undefined>>): Record<string, unknown>;
/** Fields that hold a URL; only `apiBaseUrl` may not be empty. */
export const URL_FIELDS: readonly string[];
