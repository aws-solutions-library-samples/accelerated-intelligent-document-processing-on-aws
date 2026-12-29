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

/** Each bundled extension's generated text module (src/ui/scripts/i18n/extension-messages.mjs). */
declare module '@feature-platform/*/feature-ui/src/i18n.generated' {
  import type { ReactNode } from 'react';

  export interface MessageDescriptor {
    id: string;
    defaultMessage: string;
    description: string;
  }
  export type TagFunction = (chunks: ReactNode[], key: string) => ReactNode;
  export type Values = Record<string, string | number>;
  export type RichValues = Record<string, string | number | TagFunction>;
  export interface Text {
    t(message: MessageDescriptor, values?: Values): string;
    rich(message: MessageDescriptor, values: RichValues): ReactNode[];
    number(value: number, options?: Intl.NumberFormatOptions): string;
    fixed(value: number, digits: number): string;
    date(value: string | number | Date, options?: Intl.DateTimeFormatOptions): string;
  }
  export function createText(locale: string | undefined): Text;
  export class WordedError extends Error {
    readonly descriptor: MessageDescriptor;
    readonly values?: Values;
    constructor(descriptor: MessageDescriptor, values?: Values);
  }
  export function errorText(text: Text, error: unknown): string;
}

/** Each bundled extension's English (its feature-ui/src/messages.ts). */
declare module '@feature-platform/*/feature-ui/src/messages' {
  export const messages: Record<string, { id: string; defaultMessage: string; description: string }>;
}

/*
 * Each bundled extension's page, a component of the FeatureContext the host passes (the
 * extension's own copy of the type is a subset of the host's).
 */
declare module '@feature-platform/sample-feature/feature-ui/src/App' {
  import type { ComponentType } from 'react';
  import type { FeatureContext } from '@/types/feature-platform';

  const App: ComponentType<FeatureContext>;
  export default App;
}

declare module '@feature-platform/decision-model-decider/feature-ui/src/App' {
  import type { ComponentType } from 'react';
  import type { FeatureContext } from '@/types/feature-platform';

  const App: ComponentType<FeatureContext>;
  export default App;
}

declare module '@feature-platform/idp-data-generator/feature-ui/src/App' {
  import type { ComponentType } from 'react';
  import type { FeatureContext } from '@/types/feature-platform';

  const App: ComponentType<FeatureContext>;
  export default App;
}
