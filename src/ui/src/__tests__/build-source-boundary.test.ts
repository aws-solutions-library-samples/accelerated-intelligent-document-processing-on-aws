// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The deployed stack builds the web UI from `src/ui` alone: `UICodeBuildProject`
 * in template.yaml reads the web UI source zip, which holds this directory and
 * nothing beside it, and its `npm run build` runs the lint and the type check
 * over every file under `src/`, tests included. A static import that leaves
 * `src/ui` resolves in a checkout, so every local and CI gate passes, and then
 * fails that build with "Unable to resolve path to module". A test that needs
 * code from elsewhere in the repository imports it by a path built at run time
 * (see feature-config-wire-shape.test.ts).
 */

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { describe, expect, it } from 'vitest';

const UI_ROOT = resolve(__dirname, '../..');
const SRC = join(UI_ROOT, 'src');

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return sourceFiles(path);
    return /\.(js|jsx|ts|tsx)$/.test(name) ? [path] : [];
  });
}

// `import ... from '<spec>'`, `export ... from '<spec>'`, `import '<spec>'`, and
// `import('<spec>')` / `vi.mock('<spec>')` with a literal: every form the lint's
// resolver and the type checker read.
const SPECIFIER = /(?:\bfrom\s*|\bimport\s*\(?\s*|\bvi\.mock\(\s*)['"](\.{1,2}\/[^'"]+)['"]/g;

function escapingImports(file: string, text: string): string[] {
  return [...text.matchAll(SPECIFIER)]
    .map((m) => m[1])
    .filter((spec) => relative(UI_ROOT, resolve(dirname(file), spec)).split(sep)[0] === '..');
}

describe('the web UI build source', () => {
  it('recognises an import that leaves src/ui', () => {
    const file = join(SRC, 'components', 'x', 'a.test.ts');
    expect(escapingImports(file, "import { a } from '../../../../feature-platform/x/src/a';")).toEqual([
      '../../../../feature-platform/x/src/a',
    ]);
    expect(escapingImports(file, "import { a } from '../../api/rest-client';")).toEqual([]);
  });

  it('holds no static import of a module outside src/ui', () => {
    const found = sourceFiles(SRC)
      .filter((file) => file !== __filename)
      .flatMap((file) => escapingImports(file, readFileSync(file, 'utf8')).map((spec) => `${relative(UI_ROOT, file)}: ${spec}`));
    expect(found).toEqual([]);
  });
});
