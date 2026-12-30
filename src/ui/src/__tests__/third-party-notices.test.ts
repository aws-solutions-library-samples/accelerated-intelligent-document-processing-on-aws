// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// @vitest-environment node
//
// THIRD-PARTY-LICENSES.txt in the web UI build (scripts/third-party-notices.mjs):
// every package compiled into the bundle is named in it, with its version and
// licence, in the attribution format Live Meeting Assistant uses, and the build
// stops when one is not, or when a package's licence is not settled.
import { existsSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import thirdPartyNotices, {
  HEADER,
  NO_COPYRIGHT,
  NOTICES_DIR,
  NOTICE_FILE,
  SEPARATOR,
  buildNotices,
  bundledPackages,
  checkNotices,
  chunkModuleIds,
  copyrightLines,
  describe as describeEntry,
  entryHeading,
  extensionHeader,
  formatNotices,
  packageRoot,
  upstreamEntry,
} from '../../scripts/third-party-notices.mjs';

const UI = resolve(__dirname, '..', '..');
const NM = join(UI, 'node_modules');
const version = (name: string): string => JSON.parse(readFileSync(join(NM, name, 'package.json'), 'utf8')).version;

const SAMPLE_IDS = [
  join(NM, 'dompurify/dist/purify.es.mjs'),
  join(NM, 'jszip/lib/index.js'),
  `${join(NM, 'react/index.js')}?commonjs-es-import`,
  '\0vite/preload-helper.js',
  join(UI, 'src/App.tsx'),
];

const fakeEntry = (name: string, extra: Record<string, unknown> = {}) => ({
  name,
  version: '1.0.0',
  url: `https://example.com/${name}`,
  declared: 'MIT',
  files: [{ name: 'LICENSE', text: `Copyright (c) 2020 ${name} authors\n\nPermission is hereby granted.` }],
  ...extra,
});

type Plugin = {
  apply: string;
  generateBundle: (
    this: { emitFile: (f: { fileName: string; source: string }) => void; error: (m: string) => never },
    options: object,
    bundle: Record<string, unknown>,
  ) => void;
};

const entryOf = (text: string, name: string): string => {
  const start = text.indexOf(entryHeading(name, version(name)));
  const end = text.indexOf(`\n${SEPARATOR}\n`, start);
  return text.slice(start, end === -1 ? undefined : end);
};

describe('the packages of the bundle', () => {
  it('maps module ids to the package that holds them, scoped included', () => {
    expect(packageRoot(join(NM, '@cloudscape-design/components/index.js'))).toBe(join(NM, '@cloudscape-design/components'));
    expect(packageRoot(`${join(NM, 'react/index.js')}?x=1`)).toBe(join(NM, 'react'));
    expect(packageRoot('\0commonjsHelpers.js')).toBeNull();
    expect(packageRoot(join(UI, 'src/App.tsx'))).toBeNull();
  });

  it('reads the chunks of an output bundle and leaves out assets', () => {
    const bundle = {
      'a.js': { type: 'chunk', moduleIds: ['/x/node_modules/a/index.js'] },
      'b.css': { type: 'asset', source: '' },
      'c.js': { type: 'chunk', modules: { '/x/node_modules/c/index.js': {} } },
    };
    expect(chunkModuleIds(bundle)).toEqual(['/x/node_modules/a/index.js', '/x/node_modules/c/index.js']);
  });

  it('names every bundled package with its version and licence', () => {
    const { text, packages } = buildNotices(SAMPLE_IDS);
    expect(packages.map((p) => p.name).sort()).toEqual(['dompurify', 'jszip', 'react']);
    packages.forEach((p) => expect(text).toContain(entryHeading(p.name, p.version)));
    expect(text.startsWith(`${HEADER}\n\n`)).toBe(true);
  });

  it('fails when a bundled package is missing from the file', () => {
    const { text, packages } = buildNotices(SAMPLE_IDS);
    const jszip = text.indexOf(entryHeading('jszip', version('jszip')));
    const next = text.indexOf(`\n${SEPARATOR}\n`, jszip);
    const dropped = text.slice(0, jszip) + text.slice(next + SEPARATOR.length + 2);
    expect(() => checkNotices(dropped, packages)).toThrow(/jszip/);
    expect(() => checkNotices(text, packages)).not.toThrow();
  });

  it('reads each package once, at the version installed', () => {
    const ids = [...SAMPLE_IDS, join(NM, 'react/cjs/react.production.js')];
    expect(bundledPackages(ids).filter((p) => p.name === 'react')).toHaveLength(1);
  });
});

describe('the attribution format', () => {
  it('starts with the header and separates entries with a line of 16 dashes', () => {
    expect(SEPARATOR).toBe('-'.repeat(16));
    const text = formatNotices([describeEntry(fakeEntry('b-pkg')), describeEntry(fakeEntry('a-pkg'))]);
    expect(text.startsWith(`${HEADER}\n\n** a-pkg; version 1.0.0 -- https://example.com/a-pkg\n`)).toBe(true);
    expect(text).toContain(`\n\n${SEPARATOR}\n\n** b-pkg; version 1.0.0 -- `);
    expect(text.split(`\n${SEPARATOR}\n`)).toHaveLength(2);
    expect(text).toContain('Copyright (c) 2020 a-pkg authors\nLicense: MIT\n');
    expect(text.endsWith('Permission is hereby granted.\n')).toBe(true);
  });

  it('says so when a package has no copyright statement', () => {
    const entry = describeEntry(fakeEntry('plain', { files: [{ name: 'LICENSE', text: 'Permission is granted.' }] }));
    expect(formatNotices([entry])).toContain(`-- https://example.com/plain\n${NO_COPYRIGHT}\nLicense: MIT\n`);
  });

  it('reads copyright statements and not the clauses of licence texts', () => {
    const lines = copyrightLines([
      '   (c) You must retain, in the Source form of any Derivative Works',
      'the above copyright notice and this permission notice shall be included',
      'Copyright [yyyy] [name of copyright owner]',
      'Copyright 2018 Google, Inc.',
      'Copyright (c) Meta Platforms, Inc. and affiliates.',
      'Copyright (c) Meta Platforms, Inc. and affiliates.',
    ]);
    expect(lines).toEqual(['Copyright 2018 Google, Inc.', 'Copyright (c) Meta Platforms, Inc. and affiliates.']);
  });

  it('uses the standard licence text when a package ships no licence file', () => {
    const entry = describeEntry(fakeEntry('no-file', { declared: 'Apache-2.0', files: [] }));
    expect(entry.texts[0]).toContain('Apache License');
    expect(entry.copyrights).toEqual([]);
    expect(() => describeEntry(fakeEntry('odd', { declared: 'Unknown-1.0', files: [] }))).toThrow(/notices\/spdx\/Unknown-1.0.txt/);
    ['MIT', 'Apache-2.0', 'ISC'].forEach((id) => expect(existsSync(join(NOTICES_DIR, 'spdx', `${id}.txt`))).toBe(true));
  });

  it("names an extension's bundle in its header", () => {
    expect(extensionHeader('Demo Feature')).toBe(
      'The Demo Feature extension web UI includes the following third-party software/licensing:',
    );
  });
});

describe('licence choices and what no bundle may hold', () => {
  it('states the licence the project uses for a package that offers a choice', () => {
    const { text } = buildNotices(SAMPLE_IDS);
    expect(entryOf(text, 'dompurify')).toMatch(/\nLicense: Apache-2\.0\n.*uses it under the Apache License 2\.0/);
    expect(entryOf(text, 'jszip')).toMatch(/\nLicense: MIT\n.*uses it under the MIT License/);
  });

  it('stops the build for a choice of licences that is not settled, or none', () => {
    expect(() => describeEntry(fakeEntry('dual-pkg', { declared: 'MIT OR Apache-2.0' }))).toThrow(/ELECTIONS/);
    expect(() => describeEntry(fakeEntry('undeclared', { declared: '' }))).toThrow(/declares no licence/);
  });

  it('stops the build for an AGPL package, or an MPL or EPL one with no source address', () => {
    expect(() => describeEntry(fakeEntry('agpl-pkg', { declared: 'AGPL-3.0-only' }))).toThrow(/no published bundle/);
    expect(() => describeEntry(fakeEntry('mpl-pkg', { declared: 'MPL-2.0' }))).toThrow(/SOURCES/);
    expect(() => describeEntry(fakeEntry('epl-pkg', { declared: 'EPL-2.0' }))).toThrow(/SOURCES/);
  });
});

describe('the build', () => {
  it('registers the notices plugin for vite build', () => {
    const config = readFileSync(join(UI, 'vite.config.js'), 'utf8');
    expect(config).toMatch(/import thirdPartyNotices from '\.\/scripts\/third-party-notices\.mjs';/);
    expect(config).toMatch(/thirdPartyNotices\(\{ copiedPackages: \['monaco-editor'\] \}\)/);
    const plugin = thirdPartyNotices() as Plugin;
    expect(plugin.apply).toBe('build');
    expect(typeof plugin.generateBundle).toBe('function');
  });

  it('emits the file at the root of the build, next to index.html', () => {
    const emitted: { fileName: string; source: string }[] = [];
    const plugin = thirdPartyNotices({ copiedPackages: ['monaco-editor'] }) as Plugin;
    plugin.generateBundle.call(
      {
        emitFile: (f) => emitted.push(f),
        error: (m) => {
          throw new Error(m);
        },
      },
      {},
      { 'assets/index.js': { type: 'chunk', moduleIds: SAMPLE_IDS } },
    );
    expect(emitted).toHaveLength(1);
    expect(emitted[0].fileName).toBe(NOTICE_FILE);
    expect(emitted[0].fileName).toBe('THIRD-PARTY-LICENSES.txt');
    expect(emitted[0].source.startsWith(HEADER)).toBe(true);
    // A package copied into the build whole is listed too.
    expect(emitted[0].source).toContain(entryHeading('monaco-editor', version('monaco-editor')));
  });

  it('refuses an empty bundle unless the bundle may have no third-party package', () => {
    const run = (allowEmpty: boolean) => {
      const emitted: { fileName: string; source: string }[] = [];
      const plugin = thirdPartyNotices({ header: extensionHeader('Demo'), allowEmpty }) as Plugin;
      plugin.generateBundle.call(
        {
          emitFile: (f) => emitted.push(f),
          error: (m) => {
            throw new Error(m);
          },
        },
        {},
        { 'ui-bundle.js': { type: 'chunk', moduleIds: [join(UI, 'src/App.tsx')] } },
      );
      return emitted;
    };
    expect(() => run(false)).toThrow(/would be empty/);
    expect(run(true)[0].source).toBe(`${extensionHeader('Demo')}\n`);
  });
});

describe('packages published without a licence file', () => {
  it('take the licence of their public repository at that version', () => {
    const upstream = upstreamEntry('encode-utf8', '1.0.3');
    expect(upstream?.files[0].text).toContain('MIT License');
    expect(upstream?.note).toContain('LinusU/encode-utf8');
    expect(upstreamEntry('encode-utf8', '9.9.9')).toBeNull();
    const { text } = buildNotices([join(NM, 'encode-utf8/index.js')]);
    const entry = text.slice(text.indexOf(entryHeading('encode-utf8', version('encode-utf8'))));
    expect(entry).toMatch(/^\*\* encode-utf8; version 1\.0\.3 -- [^\n]+\nCopyright \(c\) 2017-2021 Linus Unneb/);
  });

  it('say where the text comes from when it is not the repository', () => {
    const upstream = upstreamEntry('agent-base', '6.0.2');
    expect(upstream?.files.map((f) => f.text).join('\n')).toContain('Copyright (c) 2013');
    expect(upstream?.note).toMatch(/^The package is published without a licence file; the texts are the licence section of its README/);
    expect(upstream?.note).toContain('SPDX License List');
    expect(upstream?.note).not.toContain('public repository');
  });
});
