// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * Vite plugin: serve the Monaco editor from the web UI's own origin.
 *
 * `@monaco-editor/react` does not bundle the editor. Its loader adds a `<script>` for
 * `<paths.vs>/loader.js` and then loads the editor, its stylesheet, its language
 * modules and its workers from below `paths.vs`. This plugin puts the installed
 * `monaco-editor` package's `min/vs` directory at `monaco/vs/` beside `index.html` in
 * the build output, and serves the same directory at `/monaco/vs/` from the dev
 * server; `src/monaco-loader-config.ts` points the loader there. So every part of the
 * editor comes from the same origin as the rest of the UI, the content security
 * policy needs no third-party script or style source for it, and a browser with no
 * route to the public internet still gets a working editor.
 *
 * The copied files are the ones `npm ci` installed from the lockfile, so their
 * integrity is the lockfile's.
 */
import { cpSync, createReadStream, existsSync, readFileSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, normalize, resolve, sep } from 'node:path';
import process from 'node:process';

/** Where the editor's files sit, relative to `index.html`. */
export const MONACO_OUTPUT_DIR = 'monaco/vs';

const CONTENT_TYPES = {
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.ttf': 'font/ttf',
  '.json': 'application/json',
};

/** The installed `monaco-editor` package's `min/vs` directory and version. */
export function monacoSource(root = process.cwd()) {
  const require = createRequire(join(root, 'package.json'));
  const manifest = require.resolve('monaco-editor/package.json');
  const dir = join(dirname(manifest), 'min', 'vs');
  if (!existsSync(join(dir, 'loader.js'))) {
    throw new Error(`monaco-editor at ${dirname(manifest)} has no min/vs/loader.js`);
  }
  const { version } = JSON.parse(readFileSync(manifest, 'utf8'));
  return { dir, version };
}

export default function monacoAssets() {
  let source;
  let root = process.cwd();
  return {
    name: 'idp-monaco-assets',
    configResolved(config) {
      root = config.root;
    },
    configureServer(server) {
      const prefix = `/${MONACO_OUTPUT_DIR}/`;
      server.middlewares.use((req, res, next) => {
        const url = (req.url || '').split('?')[0];
        if (!url.startsWith(prefix)) return next();
        source = source || monacoSource(root);
        const file = normalize(join(source.dir, decodeURIComponent(url.slice(prefix.length))));
        if (!file.startsWith(source.dir + sep) || !existsSync(file) || !statSync(file).isFile()) {
          res.statusCode = 404;
          res.end();
          return;
        }
        const ext = file.slice(file.lastIndexOf('.'));
        res.setHeader('Content-Type', CONTENT_TYPES[ext] || 'application/octet-stream');
        createReadStream(file).pipe(res);
      });
    },
    writeBundle(options) {
      source = source || monacoSource(root);
      const outDir = resolve(root, options.dir || 'build');
      cpSync(source.dir, join(outDir, MONACO_OUTPUT_DIR), { recursive: true });
      this.info?.(`copied monaco-editor ${source.version} to ${MONACO_OUTPUT_DIR}/`);
    },
  };
}
