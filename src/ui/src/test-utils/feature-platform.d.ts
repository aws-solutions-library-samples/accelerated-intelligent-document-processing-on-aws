// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Extension modules host tests import through `@feature-platform/`, an alias only
 * the Vitest configuration defines (vite.config.js `test.alias`). The deployed
 * stack builds the web UI from `src/ui` alone, where `feature-platform/` does not
 * exist, and its `npm run build` type-checks tests too, so the type checker reads
 * these declarations instead of the extension source. Keep each one to what a
 * test calls, matching the extension's own signature.
 */

declare module '@feature-platform/pii-anonymizer/feature-ui/src/hostGraphql' {
  export function getConfig(versionName: string): Promise<Record<string, unknown>>;
}

declare module '@feature-platform/sample-health-insurance-review/feature-ui/src/hostGraphql' {
  export function getPolicyClasses(versionName: string): Promise<unknown[]>;
}
