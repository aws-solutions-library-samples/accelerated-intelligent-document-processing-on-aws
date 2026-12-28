// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * Vite plugin: serve the Monaco editor from the web UI's own origin.
 *
 * `@monaco-editor/react` does not bundle the editor. Its loader adds a `<script>` for
 * `<paths.vs>/loader.js` and then loads the editor, its stylesheet, its language
 * modules and its workers from below `paths.vs`. This plugin puts the installed
 * `monaco-editor` package's `min/vs` directory at `monaco/<version>/vs/` beside
 * `index.html` in the build output, with the package's `LICENSE` and
 * `ThirdPartyNotices.txt` at `monaco/<version>/`, and serves the same files at
 * `/monaco/<version>/` from the dev server. It also defines `__IDP_MONACO_VERSION__`,
 * which `src/monaco-loader-config.ts` uses to point the loader there. So every part of
 * the editor comes from the same origin as the rest of the UI, the content security
 * policy needs no third-party script or style source for it, and a browser with no
 * route to the public internet still gets a working editor.
 *
 * The version is in the path so that the files can be cached as immutable: a
 * published npm version never changes its contents, and a different version is a
 * different path. The licence files copied beside `vs/` are this plugin's choice,
 * so a change to `MONACO_LICENSE_FILES` or to what is copied there needs a new
 * editor version too. The deployment applies that cache class to `monaco/<version>/`
 * (`VERSIONED_EDITOR_ASSET` in `lib/idp_sdk/idp_sdk/_core/webui_bundle.py` and
 * `src/lambda/webui_deployer/index.py`).
 *
 * The copied files are the ones `npm ci` installed from the lockfile, so their
 * integrity is the lockfile's. `monaco-editor` is a direct dependency of the UI,
 * pinned to one version, because these files are taken from it.
 */
import { cpSync, createReadStream, existsSync, readFileSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, normalize, resolve, sep } from 'node:path';
import process from 'node:process';

/** The directory under which each editor version sits, relative to `index.html`. */
export const MONACO_OUTPUT_ROOT = 'monaco';
/** The package's licence files, copied beside `vs/`. */
export const MONACO_LICENSE_FILES = ['LICENSE', 'ThirdPartyNotices.txt'];
/** A version the output path may carry: a plain semantic version. */
const VERSION_SHAPE = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

const CONTENT_TYPES = {
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.ttf': 'font/ttf',
  '.json': 'application/json',
  '.txt': 'text/plain',
};

/** Where one version's files sit, relative to `index.html`: `monaco/<version>`. */
export function monacoVersionDir(version) {
  if (!VERSION_SHAPE.test(version)) {
    throw new Error(`monaco-editor version ${JSON.stringify(version)} is not a plain semantic version`);
  }
  return `${MONACO_OUTPUT_ROOT}/${version}`;
}

/** The installed `monaco-editor` package: its directory, its `min/vs` directory and version. */
export function monacoSource(root = process.cwd()) {
  const require = createRequire(join(root, 'package.json'));
  const manifest = require.resolve('monaco-editor/package.json');
  const packageDir = dirname(manifest);
  const dir = join(packageDir, 'min', 'vs');
  if (!existsSync(join(dir, 'loader.js'))) {
    throw new Error(`monaco-editor at ${packageDir} has no min/vs/loader.js`);
  }
  for (const name of MONACO_LICENSE_FILES) {
    if (!existsSync(join(packageDir, name))) {
      throw new Error(`monaco-editor at ${packageDir} has no ${name}`);
    }
  }
  const { version } = JSON.parse(readFileSync(manifest, 'utf8'));
  monacoVersionDir(version); // throws unless the version makes a plain path segment
  return { packageDir, dir, version };
}

/** The file under the installed package a dev-server path names, or null. */
function devFile(source, relative) {
  if (MONACO_LICENSE_FILES.includes(relative)) return join(source.packageDir, relative);
  if (!relative.startsWith('vs/')) return null;
  const file = normalize(join(source.dir, relative.slice('vs/'.length)));
  return file.startsWith(source.dir + sep) ? file : null;
}

export default function monacoAssets() {
  let source;
  let root = process.cwd();
  let defined;
  const load = () => (source = source || monacoSource(root));
  return {
    name: 'idp-monaco-assets',
    config(userConfig) {
      if (userConfig.root) root = resolve(userConfig.root);
      defined = load().version;
      return { define: { __IDP_MONACO_VERSION__: JSON.stringify(defined) } };
    },
    configResolved(config) {
      if (config.root !== root) {
        root = config.root;
        source = undefined;
      }
      // The loader's path comes from the version defined above, so the files must be
      // copied from the same version or the editor would not load.
      if (defined !== undefined && load().version !== defined) {
        throw new Error(`monaco-editor ${source.version} under ${root} is not the ${defined} the loader path names`);
      }
    },
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        const url = (req.url || '').split('?')[0];
        const prefix = `/${monacoVersionDir(load().version)}/`;
        if (!url.startsWith(prefix)) return next();
        const file = devFile(source, decodeURIComponent(url.slice(prefix.length)));
        if (file === null || !existsSync(file) || !statSync(file).isFile()) {
          res.statusCode = 404;
          res.end();
          return;
        }
        const ext = file.lastIndexOf('.') > file.lastIndexOf(sep) ? file.slice(file.lastIndexOf('.')) : '';
        res.setHeader('Content-Type', CONTENT_TYPES[ext] || 'application/octet-stream');
        createReadStream(file).pipe(res);
      });
    },
    writeBundle(options) {
      load();
      const outDir = resolve(root, options.dir || 'build');
      const target = join(outDir, monacoVersionDir(source.version));
      cpSync(source.dir, join(target, 'vs'), { recursive: true });
      for (const name of MONACO_LICENSE_FILES) {
        cpSync(join(source.packageDir, name), join(target, name));
      }
      this.info?.(`copied monaco-editor ${source.version} to ${monacoVersionDir(source.version)}/`);
    },
  };
}
