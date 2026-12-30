// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/*
 * Writes THIRD-PARTY-LICENSES.txt into the web UI build, next to index.html.
 *
 * Ported from Live Meeting Assistant's web UI (the same format and rules), so the
 * two projects' web UI notices read the same way.
 *
 * The list is taken from the bundle itself: every module that Rollup placed in an
 * output chunk is mapped to the npm package it came from, so the file names
 * exactly the packages compiled into the published UI, at the versions installed.
 * A package a plugin copies into the build whole (the Monaco editor, which
 * vite-plugin-monaco-assets.mjs copies to monaco/<version>/) is named by
 * `copiedPackages`. The same plugin writes the file for an extension's UI bundle,
 * next to its ui-bundle.js, with the extension's name in the header.
 *
 * Each entry gives the package's name, version and home page, the copyright lines
 * of its licence and notice files, its licence, and the text of those files (or,
 * for a package that ships none, the standard text of its licence from
 * notices/spdx/). The build stops when a package:
 *   - offers a choice of licences (an SPDX `OR`) that ELECTIONS does not settle;
 *   - is under the MPL or the EPL and SOURCES gives no address for its source;
 *   - is under the AGPL;
 *   - ships no licence file, and notices/spdx/ has no text for its licence;
 *   - or, after the file is written, is not named in it.
 *
 * No dependency beyond Node.js: the plugin runs inside `vite build`.
 */

import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import process from 'node:process';

export const NOTICE_FILE = 'THIRD-PARTY-LICENSES.txt';
export const HEADER = 'The GenAI IDP Accelerator web UI includes the following third-party software/licensing:';
/* The header of an extension's UI bundle's file. */
export const extensionHeader = (displayName) =>
  `The ${displayName} extension web UI includes the following third-party software/licensing:`;
export const SEPARATOR = '----------------';
export const NO_COPYRIGHT = 'No copyright statement was found for this project.';

const UI_ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const NOTICES_DIR = join(UI_ROOT, 'notices');

/*
 * Packages that offer a choice of licences, and the one this project uses. Every `OR`
 * licence of a bundled package must be settled here.
 */
export const ELECTIONS = {
  dompurify: {
    license: 'Apache-2.0',
    note:
      'DOMPurify is offered under the Mozilla Public License 2.0 or the Apache License 2.0; ' +
      'the GenAI IDP Accelerator uses it under the Apache License 2.0.',
  },
  jszip: {
    license: 'MIT',
    note:
      'JSZip is offered under the MIT License or the GNU General Public License 3.0 or later; ' +
      'the GenAI IDP Accelerator uses it under the MIT License.',
  },
};

/*
 * The licence of a package whose package.json declares none, read from the
 * licence file it ships. Used only when the package declares no licence.
 */
export const UNDECLARED_LICENSES = {};

/* Licences whose packages must name where their source code is. */
export const SOURCE_REQUIRED = /^(MPL|EPL)-/;
/* Licences no package in a published bundle may carry. */
export const REFUSED = /^AGPL-/;

/*
 * Where the source code of each MPL or EPL package is, at the version bundled:
 * the published npm package, and the upstream repository's tag.
 */
export const SOURCES = {};

/*
 * Copyright statements a package carries only in the banner of its code, not in
 * a licence file.
 */
export const COPYRIGHT_BANNERS = {
  dompurify: ['(c) Cure53 and other contributors'],
};

const LICENSE_FILE = /^(licen[cs]e|copying|notice|third[-_]party[-_](?:notices|licen[cs]es))(?![a-z])/i;
/* Scripts and data that only carry a licence-like name (cytoscape's license-update.mjs). */
const SCRIPT_OR_DATA_FILE = /\.(?:[cm]?[jt]sx?|json|html?|css|map|sh|py)$/i;

/* The id's file path, without Vite's query and Rolldown's virtual-module prefix. */
const filePath = (id) => {
  if (typeof id !== 'string' || id.startsWith('\0')) return null;
  const [path] = id.split('?');
  return path.startsWith('/') || /^[A-Za-z]:[\\/]/.test(path) ? path : null;
};

/*
 * The directory of the npm package a module belongs to: the last
 * `node_modules/<name>` or `node_modules/@scope/name` in its path, which is right
 * for nested node_modules too. `null` for modules outside node_modules.
 */
export const packageRoot = (id) => {
  const path = filePath(id);
  if (!path) return null;
  const parts = path.split(/[\\/]/);
  const at = parts.lastIndexOf('node_modules');
  if (at === -1 || at + 1 >= parts.length) return null;
  const width = parts[at + 1].startsWith('@') ? 2 : 1;
  if (at + width >= parts.length) return null;
  return parts.slice(0, at + 1 + width).join(sep === '\\' ? '\\' : '/') || null;
};

const repositoryUrl = (pkg) => {
  const repo = typeof pkg.repository === 'string' ? pkg.repository : pkg.repository?.url;
  if (repo) {
    let url = repo
      .replace(/^git\+/, '')
      .replace(/^git:\/\//, 'https://')
      .replace(/^git@github\.com:/, 'https://github.com/')
      .replace(/\.git$/, '');
    if (/^github:/.test(url)) url = `https://github.com/${url.slice('github:'.length)}`;
    else if (/^[\w.-]+\/[\w.-]+$/.test(url)) url = `https://github.com/${url}`;
    if (/^https?:\/\//.test(url)) return url;
  }
  if (typeof pkg.homepage === 'string' && pkg.homepage) return pkg.homepage.replace(/#readme$/, '');
  return `https://www.npmjs.com/package/${pkg.name}`;
};

/* The package's licence as one SPDX expression, from `license` or the older `licenses`. */
export const declaredLicense = (pkg) => {
  let text = '';
  if (typeof pkg.license === 'string') text = pkg.license;
  else if (pkg.license?.type) text = pkg.license.type;
  else if (Array.isArray(pkg.licenses)) {
    const types = pkg.licenses.map((l) => (typeof l === 'string' ? l : l?.type)).filter(Boolean);
    text = types.length > 1 ? types.join(' OR ') : types[0] || '';
  }
  text = text.trim();
  while (/^\(.*\)$/.test(text)) text = text.slice(1, -1).trim();
  return text;
};

export const isChoice = (expression) => /\sOR\s/.test(expression);

/* The licence and notice files at the top of a package directory, sorted by name. */
const licenseFiles = (dir) => {
  let names = [];
  try {
    names = readdirSync(dir);
  } catch {
    return [];
  }
  return names
    .filter((n) => LICENSE_FILE.test(n) && !SCRIPT_OR_DATA_FILE.test(n))
    .filter((n) => {
      try {
        return statSync(join(dir, n)).isFile();
      } catch {
        return false;
      }
    })
    .sort()
    .map((n) => ({ name: n, text: readFileSync(join(dir, n), 'utf8') }));
};

/*
 * A line that states a copyright: "Copyright (c) ...", a copyright word or sign
 * followed by a year ("Copyright 2018 ...", "(c) 2020 ...", "noVNC is Copyright
 * (C) 2022 ..."), or "Copyright" with a capital C followed by a name. Clauses of
 * licence texts that mention copyright ("(c) You must retain ...", "the above
 * copyright notice") are not statements.
 */
const STATEMENT = [
  /\bcopyright\s*(?:\(c\)|©)/i,
  /(?:\bcopyright\b|\(c\)|©)\s*(?:\(c\)\s*)?(?:\d{4})/i,
  /^Copyright\s+[A-Z0-9]/,
];
const NOT_A_STATEMENT = new RegExp(
  [
    'copyright (?:notice|owner|holder|license|licence|and license|statement|law|protection|interest|claim|rights)',
    '\\[yyyy\\]',
    '\\{yyyy\\}',
    '<year>',
    'name of copyright owner',
    'copyright \\(c\\) [<[{]',
  ].join('|'),
  'i',
);

/* The copyright statements in licence and notice texts, each once, in order. */
export const copyrightLines = (texts) => {
  const seen = new Set();
  const lines = [];
  texts.forEach((text) => {
    text.split(/\r?\n/).forEach((raw) => {
      const line = raw.replace(/^[\s#*/>-]+/, '').trim();
      if (line.length > 200 || NOT_A_STATEMENT.test(line)) return;
      if (!STATEMENT.some((re) => re.test(line))) return;
      if (!seen.has(line)) {
        seen.add(line);
        lines.push(line);
      }
    });
  });
  return lines;
};

/* The standard text of an SPDX licence, from notices/spdx/<id>.txt, or null. */
export const spdxText = (id, noticesDir = NOTICES_DIR) => {
  const file = join(noticesDir, 'spdx', `${id}.txt`);
  return existsSync(file) ? readFileSync(file, 'utf8') : null;
};

/* The SPDX ids an expression names (MIT AND Zlib -> [MIT, Zlib]). */
const licenseIds = (expression) =>
  expression
    .replace(/[()]/g, ' ')
    .split(/\s+(?:AND|OR|WITH)\s+|\s+/)
    .filter((t) => t && !/^(AND|OR|WITH)$/.test(t));

/*
 * One entry's data, checked: the licence a choice resolves to, the source
 * address an MPL or EPL licence needs, and a licence text.
 */
export const describe = (
  { name, version, url, declared, files, banners = [], notes = [] },
  noticesDir = NOTICES_DIR,
) => {
  let license = declared;
  let note = '';
  if (!declared) throw new Error(`${name} ${version} declares no licence; add it to the web UI's notices`);
  if (isChoice(declared)) {
    const election = ELECTIONS[name] || ELECTIONS[name.toLowerCase()];
    if (!election) {
      throw new Error(
        `${name} ${version} is offered under "${declared}"; choose one in ELECTIONS (scripts/third-party-notices.mjs)`,
      );
    }
    if (!declared.split(/\s+OR\s+/).includes(election.license)) {
      throw new Error(`${name} ${version}: the elected ${election.license} is not one of "${declared}"`);
    }
    license = election.license;
    note = election.note;
  }
  if (licenseIds(license).some((id) => REFUSED.test(id))) {
    throw new Error(`${name} ${version} is under ${license}, which no published bundle may hold`);
  }
  let source = [];
  if (licenseIds(license).some((id) => SOURCE_REQUIRED.test(id))) {
    const where = SOURCES[name];
    if (!where) {
      throw new Error(
        `${name} ${version} is under ${license}; add where its source code is to SOURCES (scripts/third-party-notices.mjs)`,
      );
    }
    source = where(version);
  }
  let texts = files.map((f) => f.text);
  if (!texts.length) {
    texts = licenseIds(license).map((id) => {
      const text = spdxText(id, noticesDir);
      if (!text) {
        throw new Error(`${name} ${version} ships no licence file, and notices/spdx/${id}.txt does not exist`);
      }
      return text;
    });
  }
  const copyrights = [...banners, ...copyrightLines(files.map((f) => f.text))];
  note = [note, ...notes].filter(Boolean).join(' ');
  return { name, version, url, license, declared, note, source, copyrights, texts };
};

/* The text of one entry. */
export const formatEntry = (entry) => {
  const lines = [`** ${entry.name}; version ${entry.version} -- ${entry.url}`];
  lines.push(...(entry.copyrights.length ? entry.copyrights : [NO_COPYRIGHT]));
  lines.push(`License: ${entry.license}`);
  if (entry.note) lines.push(entry.note);
  if (entry.source.length) lines.push(`Source code of ${entry.name} ${entry.version}: ${entry.source.join(' , ')}`);
  lines.push('');
  entry.texts.forEach((text, i) => {
    if (i) lines.push('');
    lines.push(text.replace(/\s+$/, ''));
  });
  return lines.join('\n');
};

export const entryHeading = (name, version) => `** ${name}; version ${version} -- `;

/* The whole file: the header, then the entries sorted by name, between separators. */
export const formatNotices = (entries, header = HEADER) => {
  const sorted = [...entries].sort((a, b) => a.name.localeCompare(b.name) || a.version.localeCompare(b.version));
  return `${header}\n\n${sorted.map(formatEntry).join(`\n\n${SEPARATOR}\n\n`)}\n`;
};

/* Throws unless every package is named, at its version, in the text. */
export const checkNotices = (text, packages, header = HEADER) => {
  if (!text.startsWith(header)) throw new Error(`${NOTICE_FILE} does not start with its header`);
  const missing = packages.filter((p) => !text.includes(entryHeading(p.name, p.version)));
  if (missing.length) {
    throw new Error(`${NOTICE_FILE} leaves out ${missing.map((p) => `${p.name} ${p.version}`).join(', ')}`);
  }
};

/* The packages (name, version, directory) the module ids come from, each once. */
export const bundledPackages = (moduleIds) => {
  const byKey = new Map();
  moduleIds.forEach((id) => {
    const root = packageRoot(id);
    if (!root || !existsSync(join(root, 'package.json'))) return;
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'));
    if (!pkg.name || !pkg.version) return;
    const key = `${pkg.name}@${pkg.version}`;
    if (!byKey.has(key)) byKey.set(key, { name: pkg.name, version: pkg.version, dir: root, pkg, parts: new Set() });
    const below = filePath(id)
      .slice(root.length + 1)
      .split(/[\\/]/);
    if (below.length > 1) byKey.get(key).parts.add(below[0]);
  });
  return [...byKey.values()].sort((a, b) => a.name.localeCompare(b.name));
};

/*
 * Packages that collect works under several licences, and the note that says
 * which of them the bundle holds, from the directories its modules come from.
 */
export const PART_NOTES = {};

/*
 * The licence files of a package published without one, taken from its public
 * repository at that version: notices/upstream/index.json, which the publisher's
 * inventory reads too. Each file is checked against the SHA-256 recorded for it.
 */
export const upstreamEntry = (name, version, noticesDir = NOTICES_DIR) => {
  const indexFile = join(noticesDir, 'upstream', 'index.json');
  if (!existsSync(indexFile)) return null;
  const index = JSON.parse(readFileSync(indexFile, 'utf8'));
  const item = (index.components || []).find((c) => c.kind === 'npm' && c.name === name && c.version === version);
  if (!item) return null;
  const files = item.files.map((f) => {
    const data = readFileSync(join(noticesDir, 'upstream', f.file));
    if (createHash('sha256').update(data).digest('hex') !== f.sha256) {
      throw new Error(`notices/upstream/${f.file} differs from the SHA-256 notices/upstream/index.json records`);
    }
    return { name: f.file, text: data.toString('utf8'), source: f.source };
  });
  // textNote says where the texts come from when it is not the package's repository
  // (its README's licence section, the SPDX License List's standard text).
  const lead =
    item.textNote || 'The package is published without a licence file; the text is from its public repository at this version';
  const note =
    `${lead.charAt(0).toUpperCase()}${lead.slice(1)} ` +
    `(${files.map((f) => f.source).join(', ')}).` +
    (item.note ? ` Note: ${item.note}.` : '');
  return { files, note };
};

/* An entry for an npm package directory. */
export const packageEntry = ({ name, version, dir, pkg, parts }, noticesDir = NOTICES_DIR) => {
  let files = licenseFiles(dir);
  const notes = PART_NOTES[name] ? [PART_NOTES[name]([...(parts || [])].sort())] : [];
  if (!files.length) {
    const upstream = upstreamEntry(name, version, noticesDir);
    if (upstream) {
      files = upstream.files;
      notes.push(upstream.note);
    }
  }
  return describe(
    {
      name,
      version,
      url: repositoryUrl(pkg),
      declared: declaredLicense(pkg) || UNDECLARED_LICENSES[name] || '',
      files,
      banners: COPYRIGHT_BANNERS[name] || [],
      notes,
    },
    noticesDir,
  );
};

/* Entries for the third-party files under public/ (notices/vendored.json). */
export const vendoredEntries = (noticesDir = NOTICES_DIR) => {
  const listFile = join(noticesDir, 'vendored.json');
  if (!existsSync(listFile)) return [];
  const list = JSON.parse(readFileSync(listFile, 'utf8'));
  return list.map((item) => {
    const files = (item.licenseFiles || []).map((f) => ({
      name: f,
      text: readFileSync(join(noticesDir, 'vendored', f), 'utf8'),
    }));
    return describe(
      {
        name: item.name,
        version: item.version,
        url: item.url,
        declared: item.license,
        files,
        banners: item.copyrights || [],
        notes: item.note ? [item.note] : [],
      },
      noticesDir,
    );
  });
};

/* The module ids of every output chunk. */
export const chunkModuleIds = (bundle) =>
  Object.values(bundle)
    .filter((item) => item.type === 'chunk')
    .flatMap((chunk) => chunk.moduleIds || Object.keys(chunk.modules || {}));

/*
 * The package directories a plugin copies into the build whole, resolved from
 * `root` (the UI directory), with the versions installed there.
 */
export const copiedPackageIds = (names, root) =>
  names.map((name) => {
    const dir = join(root, 'node_modules', ...name.split('/'));
    if (!existsSync(join(dir, 'package.json'))) throw new Error(`${name} is copied into the build but not installed`);
    return join(dir, 'package.json');
  });

/* The text of the notice file for these module ids, checked. */
export const buildNotices = (moduleIds, noticesDir = NOTICES_DIR, header = HEADER) => {
  const packages = bundledPackages(moduleIds);
  const vendored = vendoredEntries(noticesDir);
  const entries = [...packages.map((p) => packageEntry(p, noticesDir)), ...vendored];
  const text = formatNotices(entries, header);
  checkNotices(text, [...packages, ...vendored], header);
  return { text, packages, entries };
};

/*
 * The Vite plugin. `header` names the bundle (an extension passes
 * extensionHeader(<its display name>)); `copiedPackages` names packages copied
 * into the build whole; `allowEmpty` lets a bundle with no third-party package
 * (an extension whose libraries the host provides) write the header alone.
 */
export default function thirdPartyNotices({ header = HEADER, copiedPackages = [], allowEmpty = false, noticesDir = NOTICES_DIR } = {}) {
  let root = process.cwd();
  return {
    name: 'idp:third-party-notices',
    apply: 'build',
    configResolved(config) {
      root = config.root;
    },
    generateBundle(_options, bundle) {
      const ids = [...chunkModuleIds(bundle), ...copiedPackageIds(copiedPackages, root)];
      const { text, packages, entries } = buildNotices(ids, noticesDir, header);
      if (!packages.length && !allowEmpty) {
        this.error('no npm package was found in the bundle, so the notice file would be empty');
      }
      this.emitFile({ type: 'asset', fileName: NOTICE_FILE, source: entries.length ? text : `${header}\n` });
    },
  };
}
