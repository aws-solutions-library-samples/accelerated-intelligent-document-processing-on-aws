// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * Vite plugin: record which modules and files the production build put into the bundle.
 *
 * The publisher's web UI bundle stage (`lib/idp_sdk/idp_sdk/_core/webui_bundle.py`)
 * sets `IDP_UI_MODULE_GRAPH` to a file path, and this plugin writes the build's module
 * graph there: for every module in a chunk, the chunks it is in and how many of its bytes
 * were rendered (a module tree-shaken away renders none); every emitted asset with the
 * source files it was made from; and the packages a plugin copies into the output whole
 * (`copiedPackages`). The publisher turns that into the bundle's third-party notice
 * (`lib/idp_sdk/idp_sdk/_core/third_party/webui.py`), so the notice lists exactly the npm
 * packages whose code is in the published bytes.
 *
 * With the variable unset the plugin does nothing, and it never writes into the build
 * output, so the bundle is the same either way.
 */
import { writeFileSync } from 'node:fs';
import process from 'node:process';

/** The environment variable naming the file the graph is written to. */
export const MODULE_GRAPH_VARIABLE = 'IDP_UI_MODULE_GRAPH';
/** Bumped when the file's shape changes; the publisher refuses any other value. */
export const MODULE_GRAPH_SCHEMA = 1;

export default function moduleGraph({ copiedPackages = [] } = {}) {
  const modules = {};
  const assets = [];
  return {
    name: 'idp-module-graph',
    apply: 'build',
    generateBundle(_options, bundle) {
      if (!process.env[MODULE_GRAPH_VARIABLE]) return;
      for (const [fileName, item] of Object.entries(bundle)) {
        if (item.type === 'chunk') {
          for (const [id, info] of Object.entries(item.modules)) {
            const entry = (modules[id] = modules[id] || { chunks: [], renderedLength: 0 });
            entry.chunks.push(fileName);
            entry.renderedLength += info.renderedLength;
          }
        } else {
          assets.push({ fileName, originalFileNames: item.originalFileNames || [] });
        }
      }
    },
    closeBundle() {
      const out = process.env[MODULE_GRAPH_VARIABLE];
      if (!out) return;
      const graph = { schemaVersion: MODULE_GRAPH_SCHEMA, modules, assets, copiedPackages };
      writeFileSync(out, `${JSON.stringify(graph, null, 1)}\n`);
    },
  };
}
