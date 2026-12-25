// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Types of ./vite-plugin-monaco-assets.mjs for the TypeScript callers (the Vitest suite).

/** The directory under which each editor version sits, relative to `index.html`. */
export const MONACO_OUTPUT_ROOT: string;
/** The package's licence files, copied beside `vs/`. */
export const MONACO_LICENSE_FILES: string[];
/** Where one version's files sit, relative to `index.html`: `monaco/<version>`. */
export function monacoVersionDir(version: string): string;
/** The installed monaco-editor package: its directory, its `min/vs` directory and version. */
export function monacoSource(root?: string): { packageDir: string; dir: string; version: string };
/** The Vite plugin. */
export default function monacoAssets(): object;
