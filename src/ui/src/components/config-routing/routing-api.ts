// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The server operations the Routing tab uses besides saving the configuration: testing
// a table against a processed document, converting it to and from DMN XML, and checking
// one condition with the check Save runs.
import { generateClient } from '../../api/client-shim';
import {
  convertRoutingDmn as convertRoutingDmnQuery,
  testRoutingTable as testRoutingTableQuery,
  validateRoutingCondition as validateRoutingConditionQuery,
} from '../../graphql/generated';
import type { RoutingConditionCheck, RoutingTestResult } from '../../graphql/generated/operation-types';
import { readRouting, type RoutingCondition, type RoutingConfig } from './routing-types';

const client = generateClient();

export type DmnVersion = '1.5' | '1.3';

/**
 * What a routing table decides for a processed document. `routing` is the table being
 * edited, saved or not; without it the server tests the configuration the document is
 * pinned to.
 */
export const testRoutingTable = async (objectKey: string, routing?: RoutingConfig): Promise<RoutingTestResult> => {
  const r = await client.graphql({
    query: testRoutingTableQuery,
    variables: { objectKey, routing: routing ? JSON.stringify(routing) : undefined },
  });
  return r.data.testRoutingTable;
};

/** The inputs a test read, as name and value pairs. The server sends them as JSON text. */
export const testInputs = (result: Pick<RoutingTestResult, 'inputs'>): [string, unknown][] => {
  if (!result.inputs) return [];
  try {
    const parsed: unknown = typeof result.inputs === 'string' ? JSON.parse(result.inputs) : result.inputs;
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? Object.entries(parsed) : [];
  } catch {
    return [];
  }
};

/** The routing section as DMN XML. */
export const routingToDmn = async (routing: RoutingConfig, dmnVersion: DmnVersion): Promise<string> => {
  const r = await client.graphql({
    query: convertRoutingDmnQuery,
    variables: { direction: 'to_dmn', content: JSON.stringify(routing), dmnVersion },
  });
  return r.data.convertRoutingDmn.xml ?? '';
};

/**
 * A DMN file's decision table as a routing section. The server refuses what it cannot
 * read, and names no engine when the file names none: the table then keeps `engine`, the
 * one of the table it is imported into.
 */
export const routingFromDmn = async (xml: string, engine: string): Promise<RoutingConfig> => {
  const r = await client.graphql({ query: convertRoutingDmnQuery, variables: { direction: 'from_dmn', content: xml } });
  const routing = r.data.convertRoutingDmn.routing;
  const section: { tables?: { engine?: string }[] } | null = typeof routing === 'string' ? JSON.parse(routing) : routing;
  return readRouting({ ...section, tables: section?.tables?.map((table) => ({ ...table, engine: table.engine || engine })) });
};

/**
 * Whether Save would accept one routing condition, asked of the server's routing validator
 * without saving. `classes` and `policyClasses` are the editor's unsaved lists, so the
 * answer is the one Save gives for the profile being edited; `tableId` and `ruleId` word
 * the message as Save words it. An invalid condition is an answer (`valid` false, with the
 * message and, when known, the 1-based column in the test); a failed call throws.
 */
export const validateRoutingCondition = async (
  condition: RoutingCondition,
  { classes, policyClasses, tableId, ruleId }: { classes: unknown; policyClasses: unknown; tableId?: string; ruleId?: string },
): Promise<RoutingConditionCheck> => {
  const r = await client.graphql({
    query: validateRoutingConditionQuery,
    variables: {
      condition: JSON.stringify(condition),
      classes: classes == null ? undefined : JSON.stringify(classes),
      policyClasses: policyClasses == null ? undefined : JSON.stringify(policyClasses),
      tableId: tableId || undefined,
      ruleId: ruleId || undefined,
    },
  });
  return r.data.validateRoutingCondition;
};
