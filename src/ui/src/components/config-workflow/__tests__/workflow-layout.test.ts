// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Where the Workflow tab puts each node. Every node of the graph gets a box, no two boxes
 * overlap, the main line runs left to right, a routing table's rows hang under its
 * decision in order, and the queues stand right of the rows that send to them.
 */
import { describe, expect, it } from 'vitest';

import { buildWorkflowGraph } from '../workflow-graph';
import { layoutWorkflow, type Box } from '../workflow-layout';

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
        id: 'review-routing',
        rules: [rule('a', 'default'), rule('b', 'default'), rule('c', '', false), rule('d', 'ap'), rule('e', 'compliance')],
      },
    ],
  },
};

const overlap = (a: Box, b: Box): boolean => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

describe.each([[false], [true]])('the layout, with Show disabled %s', (showDisabled) => {
  const graph = buildWorkflowGraph(CONFIG, { showDisabled });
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

  it('boxes the nodes that run for each section', () => {
    expect(layout.section).not.toBeNull();
    graph.section.forEach((id) => {
      const box = layout.boxes[id];
      expect(box.x).toBeGreaterThan(layout.section!.x);
      expect(box.x + box.w).toBeLessThan(layout.section!.x + layout.section!.w);
    });
  });
});
