// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// Points @monaco-editor/react's loader at the copy of the editor the build puts at
// monaco/vs/ beside index.html (scripts/vite-plugin-monaco-assets.mjs), so the
// editor is loaded from the web UI's own origin rather than from a public CDN.
// Imported once, by main.tsx, before any editor renders.
import { loader } from '@monaco-editor/react';

/**
 * The editor's directory relative to this module's URL. The module is bundled into a
 * chunk under assets/, one level below index.html, and is served from src/ one level
 * below the dev server's root, so one level up is index.html's directory in both.
 * Held in a variable so the bundler does not try to resolve it as an asset.
 */
export const MONACO_VS_RELATIVE = '../monaco/vs';

export function monacoVsUrl(moduleUrl: string = import.meta.url): string {
  return new URL(MONACO_VS_RELATIVE, moduleUrl).href;
}

loader.config({ paths: { vs: monacoVsUrl() } });
