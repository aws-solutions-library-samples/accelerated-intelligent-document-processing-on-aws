// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
// Types for config-schema-messages.mjs, which writes the configuration editor's schema text as messages.

export interface SchemaMessage {
  id: string;
  defaultMessage: string;
  description: string;
}

export declare const TEMPLATE: string;
export declare const OUTPUT: string;
export declare function readConfigSchema(templatePath?: string): Record<string, unknown>;
export declare function schemaMessages(schema: unknown): SchemaMessage[];
export declare function renderModule(messages: SchemaMessage[]): Promise<string>;
