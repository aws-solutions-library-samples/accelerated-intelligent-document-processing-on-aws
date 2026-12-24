// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Types of ./vite-plugin-monaco-assets.mjs for the TypeScript callers (the Vitest suite).

/** Where the editor's files sit in the build output, relative to `index.html`. */
export const MONACO_OUTPUT_DIR: string;
/** The installed monaco-editor package's `min/vs` directory and version. */
export function monacoSource(root?: string): { dir: string; version: string };
/** The Vite plugin. */
export default function monacoAssets(): object;
