// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import svgr from 'vite-plugin-svgr';
import { resolve } from 'path';
import i18nCatalogs from './scripts/i18n/vite-plugin-catalogs.mjs';
import monacoAssets from './scripts/vite-plugin-monaco-assets.mjs';
import moduleGraph from './scripts/vite-plugin-module-graph.mjs';
import thirdPartyNotices from './scripts/third-party-notices.mjs';

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => ({
  // Relative asset URLs. The app uses a HashRouter and every page is served
  // from index.html at the root of its hosting prefix (`/` under CloudFront,
  // `/api/` under API Gateway hosting), so one bundle serves both modes.
  base: './',

  plugins: [
    react({
      // Use automatic JSX runtime (React 17+)
      jsxRuntime: 'automatic',
      // Include all JavaScript files for JSX transformation
      include: '**/*.{js,jsx,ts,tsx}',
    }),

    // Enable SVG import as React components
    svgr(),
    // Compile src/i18n/<locale>.json message catalogs into per-locale chunks and serve
    // the `virtual:i18n-catalogs` module (see the plugin header). Vitest reads this
    // config too, so tests see the same virtual modules as the build.
    i18nCatalogs({ catalogDir: resolve(__dirname, 'src/i18n') }),
    // Copy the installed Monaco editor to monaco/<version>/vs/ in the build and serve
    // it there in development, so the editor loads from this origin
    // (src/monaco-loader-config.ts).
    monacoAssets(),
    // Record what reached the bundle when IDP_UI_MODULE_GRAPH names a file; the
    // publisher builds the bundle's third-party notice from it. monaco-editor is listed
    // because monacoAssets copies it into the output whole, outside the module graph.
    moduleGraph({ copiedPackages: ['monaco-editor'] }),
    // Write THIRD-PARTY-LICENSES.txt next to index.html, from the npm packages
    // compiled into the bundle and the editor copied into it whole
    // (scripts/third-party-notices.mjs, the same format as Live Meeting Assistant's).
    thirdPartyNotices({ copiedPackages: ['monaco-editor'] }),
  ],

  // Ensure all .js and .jsx files are treated as JSX
  esbuild: {
    jsx: 'automatic',
  },

  // Development server configuration
  server: {
    port: 3000,
    open: true,
    // Enable CORS for AWS Amplify
    cors: true,
  },

  // Build configuration
  build: {
    outDir: 'build',
    sourcemap: mode === 'development' ? 'inline' : false,
    // Increase chunk size warning limit (suppressed for enterprise internal tool)
    chunkSizeWarningLimit: 3000,
    rollupOptions: {
      output: {
        // Manual chunking for better code splitting
        manualChunks: {
          'aws-amplify': ['aws-amplify', '@aws-amplify/ui-react'],
          // `@aws-sdk/s3-request-presigner` used to be listed here. Nothing imports
          // it any more — the browser no longer signs S3 URLs (issue #1033) — and a
          // manualChunks entry pulls its target into the graph whether or not the
          // app reaches it, so leaving it named would keep shipping the presigner.
          'aws-sdk': ['@aws-sdk/client-ssm', '@aws-sdk/client-cognito-identity'],
          cloudscape: ['@cloudscape-design/components', '@cloudscape-design/global-styles'],
          chart: ['chart.js', 'react-chartjs-2'],
          'react-vendor': ['react', 'react-dom', 'react-router'],
        },
      },
    },
    // Configure target to ensure JSX is handled
    target: 'esnext',
  },

  // Resolve configuration
  resolve: {
    alias: {
      '@': resolve(__dirname, './src'),
    },
    // Ensure proper module resolution
    extensions: ['.mjs', '.ts', '.tsx', '.js', '.jsx', '.json'],
    // For Vitest only, like the `@feature-platform` alias below: an extension page a host test
    // renders imports these by name, and Vite resolves a bare import from the importer's own
    // folder, where an extension's feature-ui has no node_modules (its bundle takes them from the
    // host at run time). Deduped, they resolve from src/ui. The app build never sees this.
    ...(mode === 'test' && {
      dedupe: ['react', 'react-dom', '@cloudscape-design/components', '@cloudscape-design/collection-hooks'],
    }),
  },

  // Define global constants
  define: {
    // Ensure process.env is available for compatibility
    'process.env': {},
  },

  // Optimize dependencies
  optimizeDeps: {
    include: [
      'react',
      'react-dom',
      'react-router',
      'aws-amplify',
      '@aws-amplify/ui-react',
      '@cloudscape-design/components',
      '@cloudscape-design/global-styles',
    ],
    exclude: ['@aws-sdk/signature-v4-multi-region'],
    esbuildOptions: {
      loader: {
        '.js': 'jsx',
      },
      // Suppress source map warnings for dependencies
      sourcemap: false,
    },
  },

  // Suppress source map warnings in development
  ...(mode === 'development' && {
    logLevel: 'info',
    clearScreen: false,
  }),

  // Test configuration (vitest)
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/setupTests.ts',
    // Every extension Vitest's own `defaultInclude` accepts
    // (`**/*.{test,spec}.?(c|m)[jt]s?(x)`), written as braces because that is
    // the syntax `scripts/tests/test_ui_test_discovery.py` can resolve without
    // Node. This was `src/**/*.test.{ts,tsx}`: two extensions, so a test written
    // as `Foo.test.jsx` — a file the eslint script lints and tsc reads — was
    // never collected, and `npx vitest run` exited 0 without mentioning it. That
    // gate asserts every test-named file under src/ui is matched by what is
    // configured here, so narrowing this list fails it rather than quietly
    // dropping suites.
    include: [
      'src/**/*.{test,spec}.{js,jsx,ts,tsx,cjs,cjsx,cts,ctsx,mjs,mjsx,mts,mtsx}',
    ],
    // Above vitest's 5s default, for CI runner variance rather than to license
    // slow tests. Rendering a Cloudscape table in jsdom costs hundreds of
    // milliseconds, and the shared CI runner has been observed ~5x slower than a
    // developer machine — enough that a test passing locally in 1s timed out
    // there. That failure mode is invisible until the pipeline runs, so it costs a
    // round-trip every time. The fix for a genuinely slow test is still to make it
    // cheaper; a real hang still fails, just later.
    testTimeout: 10000,
    // Extension code a host test drives (feature-config-wire-shape.test.ts). Defined
    // for Vitest only: the web UI is its own npm project (the publisher's bundle
    // stage builds it from src/ui), so nothing the build lints or type-checks may
    // resolve it; src/test-utils/feature-platform.d.ts declares what tests import.
    alias: {
      '@feature-platform': resolve(__dirname, '../../feature-platform'),
    },
  },

  // CSS configuration
  css: {
    modules: {
      localsConvention: 'camelCase',
    },
  },
}));
