// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The tables of a routing section: the order they run in, and the edits both editors
// make to where a table runs. The Routing Rules tab (on the table) and a step's hook list
// in Processing Settings change the same `stage`, `order` and `enabled` through these
// functions, so the two always agree. Each returns a new section and leaves the one it
// was given unchanged.
import { BLUEPRINT_STAGES, REVIEW_ROUTING_STAGE, STAGES, STAGE_POST_RULE_VALIDATION, usesOrder } from './routing-stages';
import type { RoutingConfig, RoutingTable } from './routing-types';

/** The most tables a section holds. */
export const MAX_TABLES = 20;
/** The order of a table that has none. */
export const DEFAULT_TABLE_ORDER = 100;

/** A table with its position in `routing.tables`, which the edits below take. */
export interface PlacedTable {
  index: number;
  table: RoutingTable;
}

export const tableLabel = (table: Pick<RoutingTable, 'id' | 'label'>): string => table.label?.trim() || table.id;
export const tableEnabled = (table: Pick<RoutingTable, 'enabled'>): boolean => table.enabled !== false;
export const tableOrder = (table: Pick<RoutingTable, 'order'>): number => table.order ?? DEFAULT_TABLE_ORDER;

/** A stage's place in the run; a stage this editor does not know comes after the others. */
const stageRank = (stage: string): number => {
  const rank = STAGES.indexOf(stage);
  return rank < 0 ? STAGES.length : rank;
};

/**
 * Among the tables of one point: by order where the point reads it (after extraction and
 * at the Review Routing step it does not), then as the profile lists them.
 */
const compareAtPoint = (a: PlacedTable, b: PlacedTable): number =>
  (usesOrder(a.table.stage) ? tableOrder(a.table) - tableOrder(b.table) : 0) || a.index - b.index;

/**
 * The tables in the order they run: by stage, then by order among a hook point's
 * tables. Off tables come last, in the same order.
 */
export const tablesInRunOrder = (routing: RoutingConfig): PlacedTable[] =>
  routing.tables
    .map((table, index) => ({ index, table }))
    .sort(
      (a, b) =>
        Number(!tableEnabled(a.table)) - Number(!tableEnabled(b.table)) ||
        stageRank(a.table.stage) - stageRank(b.table.stage) ||
        compareAtPoint(a, b),
    );

/** The enabled tables that run at a stage, in the order they run. */
export const tablesAtStage = (routing: RoutingConfig, stage: string): PlacedTable[] =>
  routing.tables
    .map((table, index) => ({ index, table }))
    .filter(({ table }) => table.stage === stage && tableEnabled(table))
    .sort(compareAtPoint);

/** The section with one table changed. */
export const withTable = (routing: RoutingConfig, index: number, change: Partial<RoutingTable>): RoutingConfig => ({
  ...routing,
  tables: routing.tables.map((table, position) => (position === index ? { ...table, ...change } : table)),
});

/** Where a table runs. Its order is kept: the Review Routing step ignores it, and a hook point reads it again. */
export const setTableStage = (routing: RoutingConfig, index: number, stage: string): RoutingConfig => withTable(routing, index, { stage });

export const setTableOrder = (routing: RoutingConfig, index: number, order: number): RoutingConfig => withTable(routing, index, { order });

export const setTableEnabled = (routing: RoutingConfig, index: number, enabled: boolean): RoutingConfig =>
  withTable(routing, index, { enabled });

/**
 * A table placed at a hook point, and on: what adding it to a step's hook list does. The
 * order is set where the point reads it; elsewhere the table keeps its own.
 */
export const placeTable = (routing: RoutingConfig, index: number, stage: string, order?: number): RoutingConfig =>
  withTable(routing, index, { stage, ...(order === undefined ? {} : { order }), enabled: true });

/** A table taken out of a step's hook list: it is turned off and kept, with its stage, on the Routing Rules tab. */
export const unplaceTable = (routing: RoutingConfig, index: number): RoutingConfig => setTableEnabled(routing, index, false);

/** An id no table has: `routing-table-<n>`, numbered from the number of tables. */
const newTableId = (routing: RoutingConfig): string => {
  const taken = new Set(routing.tables.map((table) => table.id));
  for (let number = routing.tables.length + 1; ; number += 1) {
    const id = `routing-table-${number}`;
    if (!taken.has(id)) return id;
  }
};

/**
 * The section with a new, empty table at the end: on, after policy rule validation
 * (the hook point both processing modes reach), with no routing rule and no action.
 */
export const addTable = (routing: RoutingConfig): RoutingConfig => ({
  ...routing,
  tables: [
    ...routing.tables,
    {
      id: newTableId(routing),
      enabled: true,
      stage: STAGE_POST_RULE_VALIDATION,
      order: DEFAULT_TABLE_ORDER,
      hit_policy: 'FIRST',
      engine: 'builtin',
      rules: [],
      default_outcome: { actions: [], reason: '' },
    },
  ],
});

export const removeTable = (routing: RoutingConfig, index: number): RoutingConfig => ({
  ...routing,
  tables: routing.tables.filter((_table, position) => position !== index),
});

/** What is wrong with where a table runs, as the editor can tell. */
export type PlacementProblem = 'reviewRoutingTaken' | 'notInBlueprintMode';

/**
 * The problems of each table's placement, by its position in `routing.tables`: a second
 * enabled table at the Review Routing step (the step runs one), and a table at a point
 * Blueprint mode does not reach. The server checks the section again when it is saved.
 */
export const placementProblems = (routing: RoutingConfig, blueprintMode: boolean): PlacementProblem[][] => {
  const firstAtReviewRouting = routing.tables.findIndex((table) => table.stage === REVIEW_ROUTING_STAGE && tableEnabled(table));
  return routing.tables.map((table, index) => {
    const problems: PlacementProblem[] = [];
    if (!tableEnabled(table)) return problems;
    if (table.stage === REVIEW_ROUTING_STAGE && index !== firstAtReviewRouting) problems.push('reviewRoutingTaken');
    if (blueprintMode && STAGES.includes(table.stage) && !BLUEPRINT_STAGES.includes(table.stage)) problems.push('notInBlueprintMode');
    return problems;
  });
};

/** One entry of a step's hook list: a Lambda hook (by its position in `postHook`) or a routing table (by its position in `routing.tables`). */
export interface HookListEntry {
  kind: 'lambda' | 'table';
  index: number;
  order: number;
}

/** A Lambda hook's order as the hook dispatcher reads it: 100 when it has none. */
const lambdaOrder = (hook: Record<string, unknown>): number => {
  const order = Number(hook.order);
  return hook.order === undefined || hook.order === null || !Number.isFinite(order) ? DEFAULT_TABLE_ORDER : Math.trunc(order);
};

/** Two names compared by code point, as the dispatcher's Python sort compares them. */
const byCodePoint = (a: string, b: string): number => {
  if (a < b) return -1;
  return a > b ? 1 : 0;
};

/**
 * A step's hook list in run order: its Lambda hooks and the enabled routing tables of its
 * stage, by order. At the same order Lambda hooks come first, by feature id, then the
 * tables in the order the section lists them, as the dispatcher orders them. After
 * extraction the tables run once, after the section map, so they follow the Lambda hooks
 * (which run per section, as the list holds them) and are not sorted among them.
 */
export const hookListOrder = (lambdaHooks: readonly Record<string, unknown>[], routing: RoutingConfig, stage: string): HookListEntry[] => {
  const featureId = (entry: HookListEntry): string => String(lambdaHooks[entry.index]?.featureId ?? '');
  const lambdas = lambdaHooks.map((hook, index): HookListEntry => ({ kind: 'lambda', index, order: lambdaOrder(hook) }));
  const tables = tablesAtStage(routing, stage).map(
    ({ index, table }): HookListEntry => ({ kind: 'table', index, order: tableOrder(table) }),
  );
  if (!usesOrder(stage)) return [...lambdas, ...tables];
  return [...lambdas, ...tables].sort(
    (a, b) =>
      a.order - b.order ||
      Number(a.kind === 'table') - Number(b.kind === 'table') ||
      (a.kind === 'lambda' ? byCodePoint(featureId(a), featureId(b)) : 0) ||
      a.index - b.index,
  );
};

/** The tables a step's hook list can add: those not already on at its stage. */
export const tablesToAdd = (routing: RoutingConfig, stage: string): PlacedTable[] =>
  routing.tables.map((table, index) => ({ index, table })).filter(({ table }) => !(table.stage === stage && tableEnabled(table)));
