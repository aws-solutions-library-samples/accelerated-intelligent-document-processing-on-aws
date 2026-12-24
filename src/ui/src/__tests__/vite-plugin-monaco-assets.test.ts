// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

import monacoAssets, { MONACO_OUTPUT_DIR, monacoSource } from '../../scripts/vite-plugin-monaco-assets.mjs';

const UI_ROOT = resolve(__dirname, '..', '..');

type Plugin = {
  configResolved: (c: { root: string }) => void;
  writeBundle: (this: { info?: (m: string) => void }, o: { dir: string }) => void;
  configureServer: (s: { middlewares: { use: (fn: Middleware) => void } }) => void;
};
type Middleware = (req: { url: string }, res: FakeResponse, next: () => void) => void;
type FakeResponse = { statusCode: number; end: () => void; setHeader: () => void };

const made: string[] = [];
afterEach(() => {
  for (const dir of made.splice(0)) rmSync(dir, { recursive: true, force: true });
});

describe('the build carries its own copy of the Monaco editor', () => {
  it('copies the installed min/vs directory to monaco/vs in the build output', () => {
    const out = mkdtempSync(join(tmpdir(), 'monaco-assets-'));
    made.push(out);
    const plugin = monacoAssets() as unknown as Plugin;
    plugin.configResolved({ root: UI_ROOT });
    plugin.writeBundle.call({}, { dir: out });

    const { dir, version } = monacoSource(UI_ROOT);
    expect(version).toMatch(/^\d+\.\d+\.\d+/);
    const loader = join(out, MONACO_OUTPUT_DIR, 'loader.js');
    expect(existsSync(loader)).toBe(true);
    expect(readFileSync(loader)).toEqual(readFileSync(join(dir, 'loader.js')));
  });

  it('serves only files inside the editor directory from the dev server', () => {
    let middleware: Middleware | undefined;
    const plugin = monacoAssets() as unknown as Plugin;
    plugin.configResolved({ root: UI_ROOT });
    plugin.configureServer({ middlewares: { use: (fn) => (middleware = fn) } });

    const ask = (url: string) => {
      const res: FakeResponse = { statusCode: 200, end: () => undefined, setHeader: () => undefined };
      let passed = false;
      middleware!({ url }, res, () => (passed = true));
      return { passed, status: res.statusCode };
    };
    expect(ask('/assets/index.js').passed).toBe(true);
    expect(ask('/monaco/vs/..%2F..%2Fpackage.json').status).toBe(404);
    expect(ask('/monaco/vs/no-such-file.js').status).toBe(404);
  });
});
