// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Feature UI bundles externalise `react-router-dom` and resolve it from
 * `window.ReactRouterDOM` (see each feature's `vite.config.ts`). The host imports
 * `react-router` rather than `react-router-dom`, so the global has to be built to
 * the shape `react-router-dom` has in React Router 7: every `react-router` export,
 * with `RouterProvider` and `HydratedRouter` taken from `react-router/dom`.
 */

import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import * as ReactRouter from 'react-router';
import { HydratedRouter, RouterProvider } from 'react-router/dom';
import { describe, expect, it } from 'vitest';

import { installFeatureHostGlobals } from './feature-host-globals';

describe('window.ReactRouterDOM', () => {
  installFeatureHostGlobals();
  const global = (window as unknown as { ReactRouterDOM: Record<string, unknown> }).ReactRouterDOM;

  it('carries every react-router export', () => {
    const missing = Object.keys(ReactRouter).filter(
      (name) => name !== 'RouterProvider' && global[name] !== ReactRouter[name as keyof typeof ReactRouter],
    );
    expect(missing).toEqual([]);
  });

  it('takes the DOM-only components from react-router/dom, as react-router-dom does', () => {
    expect(global.RouterProvider).toBe(RouterProvider);
    expect(global.HydratedRouter).toBe(HydratedRouter);
  });

  it('shares the host router instance a feature renders under', () => {
    expect(global.HashRouter).toBe(ReactRouter.HashRouter);
    expect(global.useNavigate).toBe(ReactRouter.useNavigate);
  });
});

/**
 * The other half of the contract: every feature bundle treats each router package
 * as external and resolves it to `window.ReactRouterDOM`. A package missing from
 * either list is bundled into the feature, which then renders under a router
 * instance other than the host's.
 */
describe("feature bundles' router externals", () => {
  const featurePlatform = resolve(__dirname, '../../../../../feature-platform');
  const configs = readdirSync(featurePlatform)
    .map((name) => join(featurePlatform, name, 'feature-ui', 'vite.config.ts'))
    .filter((path) => existsSync(path));

  it('finds the feature UI configurations', () => {
    expect(configs.length).toBeGreaterThan(0);
  });

  it.each(configs.map((path) => [relative(featurePlatform, path), path]))(
    '%s externalises every router package to ReactRouterDOM',
    (_name, path) => {
      const text = readFileSync(path, 'utf-8');
      const external = text.match(/external:\s*\[([\s\S]*?)\]/)?.[1] ?? '';
      const globals = text.match(/globals:\s*\{([\s\S]*?)\}/)?.[1] ?? '';
      for (const pkg of ['react-router-dom', 'react-router', 'react-router/dom']) {
        expect(external).toContain(`'${pkg}',`);
        expect(globals).toContain(`'${pkg}': 'ReactRouterDOM',`);
      }
    },
  );
});
