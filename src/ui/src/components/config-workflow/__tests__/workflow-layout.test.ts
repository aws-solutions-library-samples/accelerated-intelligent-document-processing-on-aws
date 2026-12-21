// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Where the Workflow tab puts each node. Every node of the graph gets a box, no two boxes
 * overlap, the main line runs left to right, a routing table's rows hang under its
 * decision in order, and the queues stand right of the rows that send to them.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { buildWorkflowGraph } from '../workflow-graph';
import { SIZES, layoutWorkflow, type Box } from '../workflow-layout';

const hook = (featureId: string): Record<string, unknown> => ({
  featureId,
  arn: `arn:aws:lambda:us-east-1:123456789012:function:${featureId}`,
});
const rule = (id: string, queue: string, enabled = true): Record<string, unknown> => ({
  id,
  label: id,
  enabled,
  conditions: [],
  actions: queue ? [{ type: 'review_queue', queue }] : [],
});

const CONFIG = {
  hitl: { enabled: true },
  policy_classes: [{}],
  preprocessing: { enabled: true, ...hook('redact') },
  ocr: { postHook: [hook('quality')] },
  extraction: { postHook: [hook('pii-mask')] },
  routing: {
    tables: [
      {
        id: 'ocr-gate',
        stage: 'post_ocr',
        rules: [{ id: 'again', conditions: [], actions: [{ type: 'run_from', start_at: 'classification', profile: 'careful' }] }],
      },
      {
        id: 'section-check',
        stage: 'post_extraction',
        rules: [
          { id: 'retry', conditions: [], actions: [{ type: 'run_from', start_at: 'extraction', overrides: { 'extraction.model': 'x' } }] },
        ],
      },
      {
        id: 'review-routing',
        rules: [rule('a', 'default'), rule('b', 'default'), rule('c', '', false), rule('d', 'ap'), rule('e', 'compliance')],
      },
    ],
  },
};

/** Overrides after OCR and after policy rule validation, which point forward at later steps. */
const OVERRIDES = {
  ...CONFIG,
  routing: {
    tables: [
      {
        id: 'ocr-gate',
        stage: 'post_ocr',
        rules: [
          {
            id: 'bigger',
            conditions: [],
            actions: [{ type: 'override', overrides: { 'extraction.model': 'x', 'summarization.model': 'y' } }],
          },
        ],
      },
      {
        id: 'cheaper',
        stage: 'post_rule_validation',
        rules: [{ id: 'off', conditions: [], actions: [{ type: 'override', overrides: { 'summarization.enabled': false } }] }],
      },
      CONFIG.routing.tables[2],
    ],
  },
};

/** A short Review Routing table, so the review comes up right under the other table's rows. */
const SHORT = {
  ...CONFIG,
  routing: { tables: [CONFIG.routing.tables[1], { id: 'review-routing', rules: [rule('a', 'default')] }] },
};

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const overlap = (a: Box, b: Box): boolean => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

describe.each([
  ['the profile', CONFIG, false],
  ['the profile', CONFIG, true],
  ['a short routing table', SHORT, false],
  ['overrides', OVERRIDES, false],
])('the layout of %s, with Show disabled %s', (_name, config, showDisabled) => {
  const graph = buildWorkflowGraph(config, { showDisabled });
  const layout = layoutWorkflow(graph);

  it('gives every node a box inside the canvas, and no two boxes overlap', () => {
    const boxes = graph.nodes.map((node) => [node.id, layout.boxes[node.id]] as const);
    boxes.forEach(([id, box]) => {
      expect(box, id).toBeDefined();
      expect(box.x + box.w).toBeLessThanOrEqual(layout.width);
      expect(box.y + box.h).toBeLessThanOrEqual(layout.height);
    });
    boxes.forEach(([id, box], index) =>
      boxes.slice(index + 1).forEach(([other, otherBox]) => expect(overlap(box, otherBox), `${id} and ${other}`).toBe(false)),
    );
  });

  it('runs the main line left to right, and hangs rows under their decision in order', () => {
    const xs = graph.main.map((id) => layout.boxes[id].x);
    expect(xs).toEqual([...xs].sort((a, b) => a - b));
    graph.columns.forEach((column) => {
      const decision = layout.boxes[column.decision];
      const ys = column.rows.map((id) => layout.boxes[id].y);
      expect(ys[0]).toBeGreaterThan(decision.y + decision.h);
      expect(ys).toEqual([...ys].sort((a, b) => a - b));
    });
  });

  it('puts each queue right of the rows that send to it, and gives every edge a path', () => {
    graph.edges
      .filter((edge) => edge.kind === 'queue')
      .forEach((edge) => expect(layout.boxes[edge.to].x).toBeGreaterThan(layout.boxes[edge.from].x + layout.boxes[edge.from].w));
    expect(layout.edges.map((edge) => edge.id)).toEqual(graph.edges.map((edge) => edge.id));
    layout.edges.forEach((edge) => expect(edge.points.length).toBeGreaterThanOrEqual(2));
  });

  it('puts no edge label on a box', () => {
    // The label's extent, estimated from its English text at the 12px the diagram uses.
    const texts = new Map(graph.edges.map((edge) => [edge.id, edge.label?.(intl) ?? '']));
    layout.edges
      .filter((edge) => edge.label)
      .forEach((edge) => {
        const { x, y, align } = edge.label!;
        const w = (texts.get(edge.id) ?? '').length * 6.5 + 8;
        const left = align === 'start' ? x : align === 'end' ? x - w : x - w / 2;
        const label: Box = { x: left, y: y - 8, w, h: 16 };
        const under = Object.entries(layout.boxes)
          .filter(([, box]) => overlap(label, box))
          .map(([id]) => id);
        expect(under, `${edge.id} ${texts.get(edge.id)}`).toEqual([]);
      });
  });

  it('boxes the nodes that run for each section', () => {
    expect(layout.section).not.toBeNull();
    graph.section.forEach((id) => {
      const box = layout.boxes[id];
      expect(box.x).toBeGreaterThan(layout.section!.x);
      expect(box.x + box.w).toBeLessThan(layout.section!.x + layout.section!.w);
    });
  });
});

describe('the boxes whose text runs long in French', () => {
  const graph = buildWorkflowGraph(CONFIG, { showDisabled: false });
  const layout = layoutWorkflow(graph);

  it('give the hold conditions a taller row, and start the next row below it', () => {
    const [hold, next] = graph.columns.find((column) => column.decision === 'review_routing')!.rows;

    expect(layout.boxes[hold].h).toBe(SIZES.tallRow.h);
    expect(SIZES.tallRow.h).toBeGreaterThan(SIZES.row.h);
    expect(layout.boxes[next].y).toBe(layout.boxes[hold].y + SIZES.tallRow.h + SIZES.rowGap);
    expect(layout.boxes[next].h).toBe(SIZES.row.h);
  });

  it('give Apply Review Changes a wide box', () => {
    expect(layout.boxes[graph.review!.apply].w).toBe(SIZES.wide.w);
  });
});
