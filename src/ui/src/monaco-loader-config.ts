// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
//
// Points @monaco-editor/react's loader at the copy of the editor the build puts at
// monaco/<version>/vs/ beside index.html (scripts/vite-plugin-monaco-assets.mjs), so
// the editor is loaded from the web UI's own origin rather than from a public CDN.
// The version is in the path so the deployment can cache the files as immutable.
// Imported once, by main.tsx, before any editor renders.
import { loader } from '@monaco-editor/react';

/** The installed monaco-editor version, which the build plugin defines. */
export const MONACO_VERSION: string = __IDP_MONACO_VERSION__;

/**
 * The editor's directory relative to this module's URL. The module is bundled into a
 * chunk under assets/, one level below index.html, and is served from src/ one level
 * below the dev server's root, so one level up is index.html's directory in both.
 * Held in a variable so the bundler does not try to resolve it as an asset.
 */
export const MONACO_VS_RELATIVE = `../monaco/${MONACO_VERSION}/vs`;

export function monacoVsUrl(moduleUrl: string = import.meta.url): string {
  return new URL(MONACO_VS_RELATIVE, moduleUrl).href;
}

loader.config({ paths: { vs: monacoVsUrl() } });
