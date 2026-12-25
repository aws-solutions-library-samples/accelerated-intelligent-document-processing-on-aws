// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Drift guard for the feature platform's GraphQL operations and types.
 *
 * The operations in `graphql/feature-platform.ts` are plain strings that codegen
 * does not read, and `types/feature-platform.ts` used to describe their results
 * with hand-written interfaces nothing compared against the schema. Those had
 * drifted: `availableRegions` items are nullable in the schema and were typed as
 * plain strings, and string fields such as `installTool` and `licenseMode` were
 * typed as closed unions the schema does not promise.
 *
 * Two halves now close the gap:
 *
 *  - Type level: `types/feature-platform.ts` builds each API type as a `Pick` of
 *    the generated schema type, from a field list checked with `satisfies` against
 *    the generated keys, so a field the schema drops or renames is a compile error.
 *
 *  - This test: every operation is valid against the schema of record, and the
 *    fields each one selects are exactly the field list its type is built from, so
 *    the type cannot claim a field the query never fetches, or miss one it does.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildSchema, Kind, parse, validate, type FieldNode, type OperationDefinitionNode, type SelectionSetNode } from 'graphql';
import { describe, expect, it } from 'vitest';

import * as ops from '../feature-platform';
import {
  CATALOG_FEATURE_FIELDS,
  EXTENSION_TERRAFORM_CONFIGURATION_FIELDS,
  EXTENSION_TERRAFORM_RUN_FIELDS,
  FEATURE_ENTITLEMENT_FIELDS,
  FEATURE_LAUNCH_URL_FIELDS,
  INSTALLED_FEATURE_FIELDS,
} from '../../types/feature-platform';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SCHEMA_FILE = path.resolve(HERE, '../../../../../nested/api-resolvers/src/api/schema.graphql');

// The AppSync scalars, which the schema file uses without declaring (codegen.config.mjs adds the same).
const APPSYNC_SCALARS = ['AWSJSON', 'AWSDateTime', 'AWSDate', 'AWSTimestamp', 'AWSTime', 'AWSURL', 'AWSEmail', 'AWSPhone', 'AWSIPAddress']
  .map((name) => `scalar ${name}`)
  .join('\n');

// AppSync's auth directives are not declared in the file either; assumeValidSDL skips that check.
const schema = buildSchema(`${APPSYNC_SCALARS}\n${fs.readFileSync(SCHEMA_FILE, 'utf8')}`, { assumeValidSDL: true });

/** The one operation in a document string. */
const operationOf = (source: string): OperationDefinitionNode => {
  const defs = parse(source).definitions.filter((d): d is OperationDefinitionNode => d.kind === Kind.OPERATION_DEFINITION);
  expect(defs).toHaveLength(1);
  return defs[0];
};

const fieldNodes = (set: SelectionSetNode | undefined): FieldNode[] =>
  (set?.selections ?? []).filter((s): s is FieldNode => s.kind === Kind.FIELD);

/** The fields selected on the operation's single root field, and that root field. */
const selectionOf = (source: string): { root: FieldNode; fields: string[] } => {
  const roots = fieldNodes(operationOf(source).selectionSet);
  expect(roots).toHaveLength(1);
  return { root: roots[0], fields: fieldNodes(roots[0].selectionSet).map((f) => f.name.value) };
};

const sorted = (names: readonly string[]): string[] => [...names].sort();

const OPERATIONS = Object.entries(ops as Record<string, unknown>).filter(
  (entry): entry is [string, string] => typeof entry[1] === 'string',
);

describe('feature platform operations', () => {
  it('are all found', () => {
    expect(OPERATIONS.map(([name]) => name).sort()).toEqual([
      'CHECK_FEATURE_ENTITLEMENT',
      'GET_EXTENSION_TERRAFORM_CONFIGURATION',
      'GET_EXTENSION_TERRAFORM_RUN',
      'GET_FEATURE_LAUNCH_URL',
      'LIST_CATALOG_FEATURES',
      'LIST_INSTALLED_FEATURES',
      'START_EXTENSION_TERRAFORM_RUN',
      'SUBSCRIBE_FEATURE',
      'UNSUBSCRIBE_FEATURE',
    ]);
  });

  it.each(OPERATIONS)('%s is valid against the schema of record', (_name, source) => {
    expect(validate(schema, parse(source)).map((e) => e.message)).toEqual([]);
  });
});

describe('feature platform types select what the operations select', () => {
  it.each([
    ['LIST_CATALOG_FEATURES', CATALOG_FEATURE_FIELDS],
    ['LIST_INSTALLED_FEATURES', INSTALLED_FEATURE_FIELDS],
    ['GET_FEATURE_LAUNCH_URL', FEATURE_LAUNCH_URL_FIELDS],
    ['GET_EXTENSION_TERRAFORM_CONFIGURATION', EXTENSION_TERRAFORM_CONFIGURATION_FIELDS],
    ['START_EXTENSION_TERRAFORM_RUN', EXTENSION_TERRAFORM_RUN_FIELDS],
    ['GET_EXTENSION_TERRAFORM_RUN', EXTENSION_TERRAFORM_RUN_FIELDS],
  ] as const)('%s selects exactly its type fields', (name, expected) => {
    expect(sorted(selectionOf(ops[name]).fields)).toEqual(sorted(expected));
  });

  it('activeRun selects the same fields as a run', () => {
    const { root } = selectionOf(ops.GET_EXTENSION_TERRAFORM_CONFIGURATION);
    const activeRun = fieldNodes(root.selectionSet).find((f) => f.name.value === 'activeRun');
    expect(sorted(fieldNodes(activeRun?.selectionSet).map((f) => f.name.value))).toEqual(sorted(EXTENSION_TERRAFORM_RUN_FIELDS));
  });

  it('the entitlement operations together select exactly the entitlement fields', () => {
    const selected = new Set(
      (['CHECK_FEATURE_ENTITLEMENT', 'SUBSCRIBE_FEATURE', 'UNSUBSCRIBE_FEATURE'] as const).flatMap((name) => selectionOf(ops[name]).fields),
    );
    expect(sorted([...selected])).toEqual(sorted(FEATURE_ENTITLEMENT_FIELDS));
  });

  it('each entitlement operation selects every non-null entitlement field', () => {
    // A field one operation omits must be nullable, so the shared type marks it optional.
    const type = schema.getType('FeatureEntitlement');
    if (!type || !('getFields' in type)) throw new Error('FeatureEntitlement is not an object type in the schema');
    const required = Object.values(type.getFields())
      .filter((f) => f.type.toString().endsWith('!'))
      .map((f) => f.name);
    for (const name of ['CHECK_FEATURE_ENTITLEMENT', 'SUBSCRIBE_FEATURE', 'UNSUBSCRIBE_FEATURE'] as const) {
      expect(selectionOf(ops[name]).fields).toEqual(expect.arrayContaining(required));
    }
  });
});
