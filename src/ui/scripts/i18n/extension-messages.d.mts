// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
// Types for extension-messages.mjs, which writes the bundled extensions' messages for the extraction and each bundle.

export interface ExtensionMessage {
  key: string;
  id: string;
  defaultMessage: string;
  description: string;
  /** The source file whose defineMessages call declares it. */
  file: string;
}

export interface Extension {
  /** The directory under feature-platform/. */
  name: string;
  featureId: string;
  /** The start every one of its message ids has: `extensions.<featureId in camelCase>.`. */
  prefix: string;
  /** Its feature-ui/src files that call defineMessages, sorted. */
  files: string[];
  modulePath: string;
}

export interface CollectedExtension extends Extension {
  messages: ExtensionMessage[];
}

export declare const FEATURE_PLATFORM: string;
export declare const CATALOG_DIR: string;
export declare const MIRROR: string;
export declare const MODULE_NAME: string;
export declare function camelCase(featureId: string): string;
export declare function findExtensions(root?: string): Extension[];
export declare function readMessages(file: string): ExtensionMessage[];
export declare function collect(root?: string): CollectedExtension[];
export declare function readTranslations(catalogDir?: string): Record<string, Record<string, unknown>>;
export declare function compileExtension(
  extension: CollectedExtension,
  translations: Record<string, Record<string, unknown>>,
): Record<string, Record<string, unknown[]>>;
export declare function renderMirror(extensions: CollectedExtension[]): Promise<string>;
export declare function renderModule(extension: CollectedExtension, translations: Record<string, Record<string, unknown>>): Promise<string>;
export declare function renderAll(root?: string, catalogDir?: string): Promise<Array<[string, string]>>;
