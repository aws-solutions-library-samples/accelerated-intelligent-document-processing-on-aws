// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Where the Workflow tab puts each node. Every node of the graph gets a box, no two boxes
 * overlap, the main line runs left to right, a routing table's rows hang under its
 * decision in order, and the queues stand right of the rows that send to them. An edge
 * that runs a document again, or that overrides a later step, crosses no box, and no edge
 * label, in English or French, lies on a box or on another label. No edge runs through the
 * label of a run-again edge.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { buildWorkflowGraph } from '../workflow-graph';
import { SIZES, labelWidth, layoutWorkflow, type Box, type Point } from '../workflow-layout';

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

/** A table after OCR whose one rule runs the document again from classification. */
const runAgain = (
  id: string,
  label: string,
  order: number,
  ruleLabel: string,
  action: Record<string, unknown>,
): Record<string, unknown> => ({
  id,
  label,
  stage: 'post_ocr',
  order,
  rules: [{ id: `${id}-rule`, label: ruleLabel, conditions: [{ input: 'page_count', test: '> 5' }], actions: [action] }],
});
const PLAIN_TEXT = { type: 'run_from', start_at: 'classification', profile: 'plain-text' };

/** Two tables at one hook point that both run a document again, the first's edge passing the second table. */
const TWO_AT_ONE_POINT = {
  ...CONFIG,
  ocr: { postHook: [{ ...hook('ocr-scorer'), order: 10 }] },
  routing: {
    tables: [
      runAgain('poor-scans', 'Poor scans', 20, 'Poor scan', PLAIN_TEXT),
      runAgain('long-docs', 'Long docs', 30, 'Long document', PLAIN_TEXT),
      CONFIG.routing.tables[2],
    ],
  },
};

/** A run again with overrides, whose label runs longer than the room beside the next table. */
const LONG_LABEL = {
  ...CONFIG,
  ocr: { postHook: [{ ...hook('ocr-scorer'), order: 10 }] },
  routing: {
    tables: [
      runAgain('poor-scans', 'Poor scans', 20, 'Poor scan', {
        ...PLAIN_TEXT,
        overrides: { 'extraction.model': 'us.amazon.nova-pro-v1:0', 'extraction.temperature': 0.2 },
      }),
      {
        id: 'cheaper',
        label: 'Cheaper',
        stage: 'post_classification',
        rules: [{ id: 'every', label: 'Every document', conditions: [{ input: 'page_count', test: '>= 1' }], actions: [] }],
      },
      CONFIG.routing.tables[2],
    ],
  },
};

/** Two runs again from OCR, to the left: one from after OCR and one from after classification. */
const BACK_TO_OCR = {
  ...CONFIG,
  ocr: { postHook: [{ ...hook('ocr-scorer'), order: 10 }] },
  routing: {
    tables: [
      runAgain('poor-scans', 'Poor scans', 20, 'Poor scan', { type: 'run_from', start_at: 'ocr', profile: 'careful' }),
      {
        id: 'cheaper',
        label: 'Cheaper',
        stage: 'post_classification',
        rules: [{ id: 'every', conditions: [], actions: [{ type: 'run_from', start_at: 'ocr', overrides: { 'ocr.backend': 'bedrock' } }] }],
      },
      CONFIG.routing.tables[2],
    ],
  },
};

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const LOCALES = [
  ['English', createIntl({ locale: 'en', defaultLocale: 'en' })],
  ['French', createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR })],
] as const;
const intl = LOCALES[0][1];
type LocaleIntl = (typeof LOCALES)[number][1];
/** The layout the diagram draws in a language: its run-again labels placed for their text there. */
const layoutIn = (graph: ReturnType<typeof buildWorkflowGraph>, labelIntl: LocaleIntl) =>
  layoutWorkflow(graph, (edge) => labelWidth(edge.label?.(labelIntl) ?? ''));
const overlap = (a: Box, b: Box): boolean => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
/** Whether a straight segment runs through the inside of a box; touching its side does not count. */
const crosses = ([x1, y1]: Point, [x2, y2]: Point, box: Box): boolean =>
  Math.max(x1, x2) > box.x && Math.min(x1, x2) < box.x + box.w && Math.max(y1, y2) > box.y && Math.min(y1, y2) < box.y + box.h;

describe.each([
  ['the profile', CONFIG, false],
  ['the profile', CONFIG, true],
  ['a short routing table', SHORT, false],
  ['overrides', OVERRIDES, false],
  ['two run-again tables at one hook point', TWO_AT_ONE_POINT, false],
  ['a run again with a long label', LONG_LABEL, false],
  ['two runs again back to OCR', BACK_TO_OCR, false],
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

  it.each(LOCALES)('puts no edge label on a box or on another label, in %s', (_locale, labelIntl) => {
    // The label's extent, estimated from its text at the 12px the diagram uses, and no
    // wider than the width it is cut short at.
    const drawn = layoutIn(graph, labelIntl);
    const texts = new Map(graph.edges.map((edge) => [edge.id, edge.label?.(labelIntl) ?? '']));
    const labels = drawn.edges
      .filter((edge) => edge.label)
      .map((edge) => {
        const { x, y, align, maxWidth } = edge.label!;
        const w = Math.min(labelWidth(texts.get(edge.id) ?? ''), maxWidth ?? Infinity);
        const left = align === 'start' ? x : align === 'end' ? x - w : x - w / 2;
        return { id: `${edge.id} ${texts.get(edge.id)}`, edge: edge.id, box: { x: left, y: y - 8, w, h: 16 } };
      });
    labels.forEach(({ id, box: label }) => {
      const under = Object.entries(drawn.boxes)
        .filter(([, box]) => overlap(label, box))
        .map(([box]) => box);
      expect(under, id).toEqual([]);
    });
    labels.forEach(({ id, box }, index) =>
      labels.slice(index + 1).forEach((other) => expect(overlap(box, other.box), `${id} and ${other.id}`).toBe(false)),
    );
    // No other edge runs through the label of a run-again edge.
    const reruns = new Set(graph.edges.filter((edge) => edge.kind === 'rerun').map((edge) => edge.id));
    labels
      .filter((label) => reruns.has(label.edge))
      .forEach(({ id, edge, box }) => {
        const through = drawn.edges
          .filter((other) => other.id !== edge && other.points.slice(1).some((point, index) => crosses(other.points[index], point, box)))
          .map((other) => other.id);
        expect(through, id).toEqual([]);
      });
  });

  it('runs no edge that runs a document again or overrides a later step through a box', () => {
    const reruns = new Set(graph.edges.filter((edge) => edge.kind === 'rerun' || edge.kind === 'override').map((edge) => edge.id));
    layout.edges
      .filter((edge) => reruns.has(edge.id))
      .forEach((edge) =>
        edge.points.slice(1).forEach((point, index) => {
          const through = Object.entries(layout.boxes)
            .filter(([, box]) => crosses(edge.points[index], point, box))
            .map(([id]) => id);
          expect(through, edge.id).toEqual([]);
        }),
      );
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

describe('the labels of run-again edges', () => {
  const labelsOf = (config: Record<string, unknown>, labelIntl: LocaleIntl = intl) => {
    const graph = buildWorkflowGraph(config, { showDisabled: false });
    const layout = layoutIn(graph, labelIntl);
    return graph.edges
      .filter((edge) => edge.kind === 'rerun' && edge.label)
      .map((edge) => ({ text: edge.label!(labelIntl), place: layout.edges.find((drawn) => drawn.id === edge.id)!.label! }));
  };

  it('keep a short label whole, each on its own track', () => {
    const labels = labelsOf(TWO_AT_ONE_POINT);

    expect(labels.map((label) => label.text)).toEqual(['Profile plain-text', 'Profile plain-text']);
    labels.forEach(({ text, place }) => expect(labelWidth(text)).toBeLessThanOrEqual(place.maxWidth!));
    expect(new Set(labels.map((label) => label.place.y)).size).toBe(2);
  });

  it.each([
    ['right', TWO_AT_ONE_POINT, ['Profile plain-text', 'Profile plain-text']],
    ['left', BACK_TO_OCR, ['Profile careful', 'Overrides: ocr.backend']],
  ] as const)('sit beside the table the edge leaves, for edges going %s', (direction, config, texts) => {
    const graph = buildWorkflowGraph(config, { showDisabled: false });
    const layout = layoutIn(graph, intl);
    const reruns = graph.edges.filter((edge) => edge.kind === 'rerun');
    expect(reruns.map((edge) => edge.label!(intl))).toEqual(texts);

    reruns.forEach((edge) => {
      const table = layout.boxes[graph.columns.find((column) => column.rows.includes(edge.from))!.decision];
      const { x, align } = layout.edges.find((drawn) => drawn.id === edge.id)!.label!;
      // The lanes beside a table are a lane apart, and the label starts just past the edge's.
      const gap = direction === 'right' ? x - (table.x + table.w) : table.x - x;
      expect(align).toBe(direction === 'right' ? 'start' : 'end');
      expect(gap).toBeGreaterThan(0);
      expect(gap).toBeLessThanOrEqual(SIZES.lane * 2 + SIZES.labelInset);
    });
  });

  it.each(LOCALES)('cut a label longer than its track short, in %s', (_locale, labelIntl) => {
    const [{ text, place }] = labelsOf(LONG_LABEL, labelIntl);

    expect(text).toMatch(/extraction\.model, extraction\.temperature$/);
    expect(place.maxWidth).toBeGreaterThan(0);
    expect(labelWidth(text)).toBeGreaterThan(place.maxWidth!);
  });
});
