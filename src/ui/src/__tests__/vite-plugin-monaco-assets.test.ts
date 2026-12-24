// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';

import monacoAssets, {
  MONACO_LICENSE_FILES,
  MONACO_OUTPUT_ROOT,
  monacoSource,
  monacoVersionDir,
} from '../../scripts/vite-plugin-monaco-assets.mjs';

const UI_ROOT = resolve(__dirname, '..', '..');

type Plugin = {
  config: (c: { root?: string }) => { define: Record<string, string> };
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

function lockedVersion(): string {
  const lock = JSON.parse(readFileSync(join(UI_ROOT, 'package-lock.json'), 'utf8'));
  return lock.packages['node_modules/monaco-editor'].version;
}

describe('the build carries its own copy of the Monaco editor', () => {
  it('copies the installed min/vs directory to monaco/<version>/vs in the build output', () => {
    const out = mkdtempSync(join(tmpdir(), 'monaco-assets-'));
    made.push(out);
    const plugin = monacoAssets() as unknown as Plugin;
    plugin.configResolved({ root: UI_ROOT });
    plugin.writeBundle.call({}, { dir: out });

    const { dir, version } = monacoSource(UI_ROOT);
    expect(version).toMatch(/^\d+\.\d+\.\d+/);
    expect(monacoVersionDir(version)).toBe(`${MONACO_OUTPUT_ROOT}/${version}`);
    const loader = join(out, monacoVersionDir(version), 'vs', 'loader.js');
    expect(existsSync(loader)).toBe(true);
    expect(readFileSync(loader)).toEqual(readFileSync(join(dir, 'loader.js')));
  });

  it('ships the package licence and third-party notices with the copied files', () => {
    const out = mkdtempSync(join(tmpdir(), 'monaco-assets-'));
    made.push(out);
    const plugin = monacoAssets() as unknown as Plugin;
    plugin.configResolved({ root: UI_ROOT });
    plugin.writeBundle.call({}, { dir: out });

    const { packageDir, version } = monacoSource(UI_ROOT);
    expect(MONACO_LICENSE_FILES).toEqual(['LICENSE', 'ThirdPartyNotices.txt']);
    for (const name of MONACO_LICENSE_FILES) {
      const copied = join(out, monacoVersionDir(version), name);
      expect(existsSync(copied), name).toBe(true);
      expect(readFileSync(copied)).toEqual(readFileSync(join(packageDir, name)));
    }
  });

  it('defines the version the loader configuration puts in the path', () => {
    const plugin = monacoAssets() as unknown as Plugin;
    const { define } = plugin.config({ root: UI_ROOT });
    expect(define.__IDP_MONACO_VERSION__).toBe(JSON.stringify(monacoSource(UI_ROOT).version));
  });

  it('refuses a resolved root whose editor version is not the one the loader path names', () => {
    const elsewhere = mkdtempSync(join(tmpdir(), 'monaco-root-'));
    made.push(elsewhere);
    const pkg = join(elsewhere, 'node_modules', 'monaco-editor');
    mkdirSync(join(pkg, 'min', 'vs'), { recursive: true });
    writeFileSync(join(pkg, 'package.json'), JSON.stringify({ name: 'monaco-editor', version: '0.0.1' }));
    writeFileSync(join(pkg, 'min', 'vs', 'loader.js'), '');
    for (const name of MONACO_LICENSE_FILES) writeFileSync(join(pkg, name), '');
    writeFileSync(join(elsewhere, 'package.json'), '{}');

    const plugin = monacoAssets() as unknown as Plugin;
    plugin.config({ root: UI_ROOT });
    expect(() => plugin.configResolved({ root: elsewhere })).toThrow(/is not the .* the loader path names/);
  });

  it('refuses a version that would not make a plain path segment', () => {
    for (const version of ['', '../1.0.0', '1.0', '1.0.0/x', 'latest']) {
      expect(() => monacoVersionDir(version), version).toThrow(/not a plain semantic version/);
    }
  });

  it('serves only files inside the editor directory from the dev server', () => {
    let middleware: Middleware | undefined;
    const plugin = monacoAssets() as unknown as Plugin;
    plugin.configResolved({ root: UI_ROOT });
    plugin.configureServer({ middlewares: { use: (fn) => (middleware = fn) } });
    const base = `/${monacoVersionDir(monacoSource(UI_ROOT).version)}`;

    const ask = (url: string) => {
      const res: FakeResponse = { statusCode: 200, end: () => undefined, setHeader: () => undefined };
      let passed = false;
      middleware!({ url }, res, () => (passed = true));
      return { passed, status: res.statusCode };
    };
    expect(ask('/assets/index.js').passed).toBe(true);
    expect(ask(`${base}/vs/..%2F..%2Fpackage.json`).status).toBe(404);
    expect(ask(`${base}/vs/no-such-file.js`).status).toBe(404);
    expect(ask(`${base}/package.json`).status).toBe(404);
  });
});

describe('the editor the build copies is a pinned direct dependency', () => {
  it('names monaco-editor in dependencies at exactly the lockfile version', () => {
    const manifest = JSON.parse(readFileSync(join(UI_ROOT, 'package.json'), 'utf8'));
    expect(manifest.dependencies['monaco-editor']).toBe(lockedVersion());
    const lock = JSON.parse(readFileSync(join(UI_ROOT, 'package-lock.json'), 'utf8'));
    expect(lock.packages[''].dependencies['monaco-editor']).toBe(lockedVersion());
    expect(lock.packages['node_modules/monaco-editor'].peer).toBeUndefined();
  });
});

describe('the repository NOTICE names the editor the build ships', () => {
  it('lists monaco-editor, its licence and where the build puts its notices', () => {
    const notice = readFileSync(join(UI_ROOT, '..', '..', 'NOTICE'), 'utf8');
    expect(notice).toMatch(/npm package monaco-editor/);
    expect(notice).toMatch(/MIT License/);
    expect(notice).toMatch(/ThirdPartyNotices\.txt/);
    expect(notice).toMatch(/monaco\/<version>\//);
  });
});
