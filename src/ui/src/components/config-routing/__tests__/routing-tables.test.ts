// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The tables of a routing section: reading several, the order they run in, a step's hook
 * list in run order, and the edits both editors make to where a table runs.
 */

import { describe, expect, it } from 'vitest';

import { hookStageOfPath } from '../routing-stages';
import {
  addTable,
  hookListOrder,
  placeTable,
  placementProblems,
  removeTable,
  reviewRoutingUsesBuiltIn,
  ruleStageProblems,
  setTableEnabled,
  setTableOrder,
  setTableStage,
  tableLabel,
  tablesAtStage,
  tablesInRunOrder,
  tablesToAdd,
  unplaceTable,
} from '../routing-tables';
import { readRouting, refusedTableId, routingRefusal, type RoutingConfig, type RoutingRule, type RoutingTable } from '../routing-types';

const table = (id: string, stage: string, extra: Partial<RoutingTable> = {}): RoutingTable => ({
  id,
  stage,
  hit_policy: 'FIRST',
  engine: 'builtin',
  rules: [],
  default_outcome: { actions: [], reason: '' },
  ...extra,
});

const SECTION: RoutingConfig = {
  tables: [
    table('review-routing', 'after_policy_rule_validation'),
    table('escalate', 'post_rule_validation', { label: 'Escalate on low confidence' }),
    table('statement-checks', 'post_classification', { enabled: false }),
    table('ocr-late', 'post_ocr', { order: 200 }),
    table('ocr-quality', 'post_ocr', { order: 20 }),
  ],
  max_consecutive_placements: 3,
};

const ids = (placed: { table: RoutingTable }[]): string[] => placed.map((entry) => entry.table.id);

describe('reading a section with several tables', () => {
  it('keeps the tables in the order the profile holds them, with their label, switch and order', () => {
    const routing = readRouting(SECTION);

    expect(routing.tables.map((entry) => entry.id)).toEqual(['review-routing', 'escalate', 'statement-checks', 'ocr-late', 'ocr-quality']);
    expect(routing.tables[1].label).toBe('Escalate on low confidence');
    expect(routing.tables[2].enabled).toBe(false);
    expect(routing.tables[4].order).toBe(20);
  });

  it('adds none of the new settings to a table that has none, so it saves as it was read', () => {
    const [read] = readRouting({ tables: [{ id: 'review-routing', rules: [] }] }).tables;

    expect(Object.keys(read)).not.toContain('label');
    expect(Object.keys(read)).not.toContain('enabled');
    expect(Object.keys(read)).not.toContain('order');
  });

  it('names a table by its label, and by its id when the label is empty', () => {
    expect(tableLabel(SECTION.tables[1])).toBe('Escalate on low confidence');
    expect(tableLabel(SECTION.tables[0])).toBe('review-routing');
    expect(tableLabel({ id: 'x', label: '  ' })).toBe('x');
  });
});

describe('the order tables run in', () => {
  it('is by stage, then by order at a hook point, with an off table where it would run', () => {
    expect(ids(tablesInRunOrder(SECTION))).toEqual(['ocr-quality', 'ocr-late', 'statement-checks', 'escalate', 'review-routing']);
  });

  it('does not move a table that is turned off or on', () => {
    const before = ids(tablesInRunOrder(SECTION));

    expect(ids(tablesInRunOrder(setTableEnabled(SECTION, 4, false)))).toEqual(before);
    expect(ids(tablesInRunOrder(setTableEnabled(SECTION, 2, true)))).toEqual(before);
  });

  it('puts the tables after extraction between Classification and Policy rule validation, ignoring their order', () => {
    const routing: RoutingConfig = {
      ...SECTION,
      tables: [
        table('rules', 'post_rule_validation'),
        table('sections-late', 'post_extraction', { order: 900 }),
        table('classes', 'post_classification'),
        table('sections-early', 'post_extraction', { order: 1 }),
      ],
    };

    expect(ids(tablesInRunOrder(routing))).toEqual(['classes', 'sections-late', 'sections-early', 'rules']);
  });

  it('ignores order at the Review Routing step, and keeps the profile order there', () => {
    const routing: RoutingConfig = {
      ...SECTION,
      tables: [
        table('second', 'after_policy_rule_validation', { order: 1 }),
        table('first', 'after_policy_rule_validation', { order: 900 }),
      ],
    };

    expect(ids(tablesInRunOrder(routing))).toEqual(['second', 'first']);
  });

  it('puts a stage this editor does not know after the known ones', () => {
    const routing: RoutingConfig = { ...SECTION, tables: [table('later', 'post_summarization'), table('ocr', 'post_ocr')] };

    expect(ids(tablesInRunOrder(routing))).toEqual(['ocr', 'later']);
  });

  it('lists the enabled tables of one stage, by order', () => {
    expect(ids(tablesAtStage(SECTION, 'post_ocr'))).toEqual(['ocr-quality', 'ocr-late']);
    expect(ids(tablesAtStage(SECTION, 'post_classification'))).toEqual([]);
  });
});

describe("a step's hook list", () => {
  const hooks = [
    { featureId: 'ocr-scorer', arn: 'arn:a', order: 10 },
    { featureId: 'crm-sync', arn: 'arn:b' },
    { featureId: 'audit', arn: 'arn:c', order: 20 },
  ];

  it('lists Lambda hooks and the tables of its stage by order, Lambda hooks first at the same order', () => {
    expect(hookListOrder(hooks, readRouting(SECTION), 'post_ocr')).toEqual([
      { kind: 'lambda', index: 0, order: 10 },
      { kind: 'lambda', index: 2, order: 20 },
      { kind: 'table', index: 4, order: 20 },
      // A Lambda hook with no order runs at 100, as the dispatcher reads it.
      { kind: 'lambda', index: 1, order: 100 },
      { kind: 'table', index: 3, order: 200 },
    ]);
  });

  it('reads the orders the configuration API returns as text, of hooks and tables alike', () => {
    const asText = [
      { featureId: 'ocr-scorer', arn: 'arn:a', order: '10' },
      { featureId: 'late-check', arn: 'arn:b', order: '30' },
    ];
    const routing = readRouting({ tables: [{ id: 'poor-scans', stage: 'post_ocr', order: '20' }] });

    expect(hookListOrder(asText, routing, 'post_ocr')).toEqual([
      { kind: 'lambda', index: 0, order: 10 },
      { kind: 'table', index: 0, order: 20 },
      { kind: 'lambda', index: 1, order: 30 },
    ]);
  });

  it('breaks a tie as the dispatcher does: Lambda hooks by feature id, tables as the section lists them', () => {
    const tied = [
      { featureId: 'b-hook', arn: 'arn:b', order: 50 },
      { featureId: 'B-hook', arn: 'arn:c', order: 50 },
    ];
    const routing: RoutingConfig = {
      ...SECTION,
      tables: [table('zeta', 'post_ocr', { order: 50 }), table('alpha', 'post_ocr', { order: 50 })],
    };

    expect(hookListOrder(tied, routing, 'post_ocr')).toEqual([
      // Python sorts by code point, so an upper-case letter comes first.
      { kind: 'lambda', index: 1, order: 50 },
      { kind: 'lambda', index: 0, order: 50 },
      { kind: 'table', index: 0, order: 50 },
      { kind: 'table', index: 1, order: 50 },
    ]);
  });

  it('holds no table of another stage, and no off table', () => {
    expect(hookListOrder([], readRouting(SECTION), 'post_classification')).toEqual([]);
  });

  it('belongs to the post-step list of OCR, Classification, Extraction and Policy rule validation only', () => {
    expect(hookStageOfPath('ocr.postHook')).toBe('post_ocr');
    expect(hookStageOfPath('classification.postHook')).toBe('post_classification');
    expect(hookStageOfPath('extraction.postHook')).toBe('post_extraction');
    expect(hookStageOfPath('rule_validation.postHook')).toBe('post_rule_validation');
    expect(hookStageOfPath('summarization.postHook')).toBeUndefined();
    expect(hookStageOfPath('ocr.postHook[0].args')).toBeUndefined();
  });

  it('lists the tables after extraction below the Lambda hooks, as the lists hold them, whatever their order', () => {
    const routing: RoutingConfig = {
      ...SECTION,
      tables: [table('late', 'post_extraction', { order: 900 }), table('early', 'post_extraction', { order: 1 })],
    };

    expect(hookListOrder(hooks, routing, 'post_extraction')).toEqual([
      { kind: 'lambda', index: 0, order: 10 },
      { kind: 'lambda', index: 1, order: 100 },
      { kind: 'lambda', index: 2, order: 20 },
      { kind: 'table', index: 0, order: 900 },
      { kind: 'table', index: 1, order: 1 },
    ]);
  });

  it('can add the tables that are not on at its stage', () => {
    expect(ids(tablesToAdd(SECTION, 'post_ocr'))).toEqual(['review-routing', 'escalate', 'statement-checks']);
  });
});

describe('where a table runs, as both editors change it', () => {
  it('is placed at a hook point with an order, and turned on, by adding it to a hook list', () => {
    const placed = placeTable(SECTION, 2, 'post_ocr', 50);

    expect(placed.tables[2]).toMatchObject({ id: 'statement-checks', stage: 'post_ocr', order: 50, enabled: true });
    expect(ids(tablesAtStage(placed, 'post_ocr'))).toEqual(['ocr-quality', 'statement-checks', 'ocr-late']);
    // The section given is not changed.
    expect(SECTION.tables[2].stage).toBe('post_classification');
  });

  it('keeps its own order when it is added after extraction, where order is not read', () => {
    expect(placeTable(SECTION, 4, 'post_extraction').tables[4]).toMatchObject({ stage: 'post_extraction', order: 20, enabled: true });
    expect(Object.keys(placeTable(SECTION, 1, 'post_extraction').tables[1])).not.toContain('order');
  });

  it('is turned off, and keeps its stage and order, when it is removed from a hook list', () => {
    const removed = unplaceTable(SECTION, 4);

    expect(removed.tables[4]).toMatchObject({ stage: 'post_ocr', order: 20, enabled: false });
    expect(ids(tablesAtStage(removed, 'post_ocr'))).toEqual(['ocr-late']);
  });

  it('changes stage, order and switch one at a time, and nothing else of the table', () => {
    const moved = setTableStage(SECTION, 1, 'post_ocr');
    expect(moved.tables[1]).toEqual({ ...SECTION.tables[1], stage: 'post_ocr' });
    expect(setTableOrder(SECTION, 1, 5).tables[1]).toEqual({ ...SECTION.tables[1], order: 5 });
    expect(setTableEnabled(SECTION, 2, true).tables[2]).toEqual({ ...SECTION.tables[2], enabled: true });
    expect(ids(tablesAtStage(setTableOrder(moved, 1, 5), 'post_ocr'))).toEqual(['escalate', 'ocr-quality', 'ocr-late']);
  });

  it('adds an empty table under a new id, after policy rule validation, and removes one', () => {
    const added = addTable(readRouting({ tables: [{ id: 'review-routing' }] }));

    expect(added.tables.map((entry) => entry.id)).toEqual(['review-routing', 'routing-table-2']);
    expect(added.tables[1]).toMatchObject({ stage: 'post_rule_validation', order: 100, enabled: true, rules: [] });
    expect(addTable(added).tables[2].id).toBe('routing-table-3');
    expect(removeTable(added, 0).tables.map((entry) => entry.id)).toEqual(['routing-table-2']);
  });
});

describe('what is wrong with where tables run', () => {
  it('is a second table on at the Review Routing step, which runs one', () => {
    const routing: RoutingConfig = {
      ...SECTION,
      tables: [
        table('a', 'after_policy_rule_validation'),
        table('b', 'after_policy_rule_validation'),
        table('c', 'after_policy_rule_validation', { enabled: false }),
      ],
    };

    expect(placementProblems(routing, false)).toEqual([[], ['reviewRoutingTaken'], []]);
  });

  it('is a table after OCR or classification in Blueprint mode, on or off, as the server refuses both', () => {
    // statement-checks is off after classification.
    expect(placementProblems(SECTION, true)).toEqual([[], [], ['notInBlueprintMode'], ['notInBlueprintMode'], ['notInBlueprintMode']]);
    expect(placementProblems(SECTION, false)).toEqual([[], [], [], [], []]);
    expect(placementProblems({ ...SECTION, tables: [table('sections', 'post_extraction')] }, true)).toEqual([['notInBlueprintMode']]);
  });
});

describe('a refusal from the server', () => {
  it('names the table it is about, or is about the section', () => {
    expect(refusedTableId("Routing table 'ocr-quality', rule 'r': the action type 'run_from' is not supported")).toBe('ocr-quality');
    expect(routingRefusal('Error: The routing section must hold exactly one table; it holds 2')).toBe(
      'The routing section must hold exactly one table; it holds 2',
    );
    expect(refusedTableId('The routing section must hold exactly one table; it holds 2')).toBeUndefined();
  });
});

describe('the routing rules a table cannot run at its stage', () => {
  const ruleOf = (id: string, inputs: string[], actions: RoutingRule['actions'] = []): RoutingRule => ({
    id,
    label: '',
    enabled: true,
    conditions: inputs.map((input) => ({ input, path: input === 'field_value' ? 'Invoice:Total' : '', aggregate: 'any', test: '> 0' })),
    actions,
    reason: '',
  });
  const TO_QUEUE = [{ type: 'review_queue', queue: 'default' }];
  // The rules of a Review Routing table, as they would be read after a move to OCR.
  const RULES = [
    ruleOf('alerts', ['confidence_alert_count'], TO_QUEUE),
    ruleOf('pages', ['page_count']),
    ruleOf('totals', ['field_value', 'field_value', 'document_class']),
    { ...ruleOf('off', ['confidence_alert_count']), enabled: false },
    ruleOf('again', [], [{ type: 'run_from', start_at: 'extraction', profile: 'other' }]),
  ];

  it('are those reading an input with no value there, each input once, and those whose outcome a table there cannot take', () => {
    expect(ruleStageProblems(RULES, 'post_ocr')).toEqual([
      { index: 0, ruleId: 'alerts', inputs: ['confidence_alert_count'], outcome: true },
      { index: 2, ruleId: 'totals', inputs: ['field_value', 'document_class'], outcome: false },
      // The server checks a disabled rule too.
      { index: 3, ruleId: 'off', inputs: ['confidence_alert_count'], outcome: false },
      // After OCR a document can run again from classification only.
      { index: 4, ruleId: 'again', inputs: [], outcome: true },
    ]);
  });

  it('are none at the Review Routing step, where the rules came from', () => {
    expect(ruleStageProblems(RULES, 'after_policy_rule_validation')).toEqual([]);
  });

  it('include a start step Blueprint mode does not have', () => {
    expect(ruleStageProblems([RULES[4]], 'post_rule_validation', true)).toEqual([{ index: 0, ruleId: 'again', inputs: [], outcome: true }]);
    expect(ruleStageProblems([RULES[4]], 'post_rule_validation', false)).toEqual([]);
  });
});

describe('the Review Routing step with no table', () => {
  it('uses the built-in routing rules, and not when a table there is only off', () => {
    expect(reviewRoutingUsesBuiltIn({ ...SECTION, tables: [table('a', 'post_ocr')] })).toBe(true);
    expect(reviewRoutingUsesBuiltIn({ ...SECTION, tables: [table('a', 'after_policy_rule_validation', { enabled: false })] })).toBe(false);
    expect(reviewRoutingUsesBuiltIn(SECTION)).toBe(false);
  });
});
