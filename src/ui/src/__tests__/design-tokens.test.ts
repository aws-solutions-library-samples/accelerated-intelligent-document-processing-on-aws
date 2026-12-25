// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Colours in the UI's own styles come from Cloudscape design tokens
 * (`@cloudscape-design/design-tokens`), so they follow the Cloudscape theme, dark mode
 * included, rather than a hex copied from an older theme.
 *
 * A token is a string such as `var(--color-text-body-secondary-yna5sb, #424650)`. The custom
 * property it names is declared by the stylesheet of `@cloudscape-design/components`, and its
 * hashed suffix belongs to one release of that package: a design-tokens release from a
 * different week names properties the installed components never declare, and every token
 * then falls back to its light-mode hex, in dark mode too, with nothing visibly broken. So
 * design-tokens is pinned to the release published with the installed components, and this
 * test fails when the two drift apart: upgrade both together.
 */

import { readdirSync, readFileSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, relative, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import * as tokens from '@cloudscape-design/design-tokens';

const UI_ROOT = resolve(__dirname, '../..');
const SRC = join(UI_ROOT, 'src');
const require = createRequire(import.meta.url);

const packageDir = (name: string): string => dirname(require.resolve(`${name}/package.json`));

const sourceFiles = (dir: string): string[] =>
  readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === '__tests__' ? [] : sourceFiles(path);
    return /\.(ts|tsx)$/.test(name) && !/\.test\.(ts|tsx)$/.test(name) ? [path] : [];
  });

/** The token names each source file imports from the design-tokens package. */
const importedTokens = (): Map<string, string[]> => {
  const found = new Map<string, string[]>();
  for (const path of sourceFiles(SRC)) {
    for (const match of readFileSync(path, 'utf8').matchAll(/import\s*\{([^}]*)\}\s*from\s*'@cloudscape-design\/design-tokens'/g)) {
      const names = match[1]
        .split(',')
        .map((name) => name.trim())
        .filter(Boolean);
      found.set(relative(SRC, path), [...(found.get(relative(SRC, path)) ?? []), ...names]);
    }
  }
  return found;
};

const PROPERTY = /^var\((--[\w-]+), (#[0-9a-f]+|rgba?\([^)]*\))\)$/;

describe('Cloudscape design tokens', () => {
  const componentsCss = readFileSync(
    join(packageDir('@cloudscape-design/components'), 'internal/base-component/styles.scoped.css'),
    'utf8',
  );
  const visualRefresh = JSON.parse(
    readFileSync(join(packageDir('@cloudscape-design/design-tokens'), 'index-visual-refresh.json'), 'utf8'),
  ) as {
    tokens: Record<string, { $value: string | { light: string; dark: string } }>;
  };
  const imported = importedTokens();

  it('is pinned to one release, so an install cannot pair it with other components', () => {
    const manifest = JSON.parse(readFileSync(join(UI_ROOT, 'package.json'), 'utf8')) as { dependencies: Record<string, string> };
    expect(manifest.dependencies['@cloudscape-design/design-tokens']).toMatch(/^\d+\.\d+\.\d+$/);
  });

  it('is used by the UI (otherwise the checks below check nothing)', () => {
    expect(imported.size).toBeGreaterThan(0);
  });

  it('names custom properties the installed components declare, for every token the UI imports', () => {
    const undeclared: string[] = [];
    for (const [file, names] of imported) {
      for (const name of names) {
        const value = (tokens as Record<string, unknown>)[name];
        const property = typeof value === 'string' ? PROPERTY.exec(value)?.[1] : undefined;
        if (!property || !componentsCss.includes(`${property}:`)) undeclared.push(`${file}: ${name} (${String(value)})`);
      }
    }
    expect(undeclared).toEqual([]);
  });

  it('gives every token the UI imports a dark-mode value of its own', () => {
    const kebab = (name: string): string => name.replace(/[A-Z0-9]+/g, (part) => `-${part.toLowerCase()}`);
    const missing = [...new Set([...imported.values()].flat())].filter((name) => {
      const value = visualRefresh.tokens[kebab(name)]?.$value;
      return !value || typeof value === 'string' || !value.dark;
    });
    expect(missing).toEqual([]);
  });
});

describe('custom properties named after a Cloudscape token', () => {
  // Cloudscape declares each token's property only under its hashed name
  // (`--color-border-divider-default-nr68jt`), so `var(--color-border-divider-default, #e9ebed)`
  // never resolves and its fallback always applies, in dark mode too. Code imports the token
  // instead; a stylesheet reads a property of its own that its component sets from the token.
  const tokenNames = new Set(
    Object.keys(
      (
        JSON.parse(readFileSync(join(packageDir('@cloudscape-design/design-tokens'), 'index-visual-refresh.json'), 'utf8')) as {
          tokens: Record<string, unknown>;
        }
      ).tokens,
    ),
  );
  const stylesAndCode = (dir: string): string[] =>
    readdirSync(dir).flatMap((name) => {
      const path = join(dir, name);
      if (statSync(path).isDirectory()) return name === '__tests__' ? [] : stylesAndCode(path);
      return /\.(ts|tsx|css|scss)$/.test(name) && !/\.test\.(ts|tsx)$/.test(name) ? [path] : [];
    });

  /** Each `var(--<token name>` in the text, at its line. */
  const unhashed = (text: string): string[] =>
    text
      .split('\n')
      .flatMap((line, index) =>
        [...line.matchAll(/var\(\s*--([\w-]+)/g)].filter((match) => tokenNames.has(match[1])).map((match) => `${index + 1}: --${match[1]}`),
      );

  it('knows the token names (otherwise the check below checks nothing)', () => {
    expect(tokenNames.has('color-border-divider-default')).toBe(true);
    expect(unhashed("backgroundColor: 'var(--color-border-divider-default, #e9ebed)'")).toEqual(['1: --color-border-divider-default']);
    expect(unhashed(String(tokens.colorBorderDividerDefault))).toEqual([]);
  });

  it('are never referenced unhashed in the UI source or its stylesheets', () => {
    const found = stylesAndCode(SRC).flatMap((path) => unhashed(readFileSync(path, 'utf8')).map((hit) => `${relative(SRC, path)}:${hit}`));
    expect(found).toEqual([]);
  });
});

describe('the metric-group grey', () => {
  it('is a design token in every file that used the hardcoded #687078', () => {
    const hardcoded = sourceFiles(SRC)
      .filter((path) => /#687078/i.test(readFileSync(path, 'utf8')))
      .map((path) => relative(SRC, path));
    expect(hardcoded).toEqual([]);
  });
});
