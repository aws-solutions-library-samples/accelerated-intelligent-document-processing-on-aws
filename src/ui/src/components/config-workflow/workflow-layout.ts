// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Where each node of a workflow graph goes, and the path of each edge. A fixed grid, in
// pixels, so the Workflow tab draws the same picture for the same profile:
//
// - the main line runs left to right, with the nodes that run for each section in a box;
// - a routing table's rows hang under its decision, in the order they are tried;
// - the review queues stand in a column right of the rows that send to them, each once;
// - the review of a held document runs along the bottom, with its edges back up;
// - an edge that runs a document again, or that overrides the settings of a later step,
//   leaves its row sideways, rises beside its table to a track of its own under the main
//   line, where no box stands, and rises into its step.
//
// Boxes have fixed sizes, and a label that does not fit is cut short where it is drawn.
// The hold conditions row is taller, so its text can wrap where French runs long. The
// label of a run-again edge sits on its track, in the first stretch of it no other edge
// crosses that holds the label, and is cut short when no stretch does.
import type { WorkflowEdge, WorkflowGraph, WorkflowNode } from './workflow-graph';

export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

export type Point = readonly [number, number];

export interface EdgePath {
  id: string;
  points: Point[];
  /**
   * Where the edge's label goes: centred on the point, starting right of it, or ending left
   * of it. A label wider than `maxWidth` is cut short there, with its whole text on hover.
   */
  label?: { x: number; y: number; align: 'middle' | 'start' | 'end'; maxWidth?: number };
}

export interface WorkflowLayout {
  width: number;
  height: number;
  boxes: Record<string, Box>;
  /** The box around the nodes that run for each section; null when there are none. */
  section: Box | null;
  edges: EdgePath[];
}

export const SIZES = {
  pad: 24,
  /** Room above the main line for the label of the section box. */
  sectionLabel: 30,
  sectionInset: 14,
  step: { w: 140, h: 64 },
  wide: { w: 220, h: 64 },
  terminal: { w: 124, h: 52 },
  hook: { w: 116, h: 48 },
  row: { w: 330, h: 54 },
  /** A row whose title, outcome and conditions wrap: the hold conditions. */
  tallRow: { w: 330, h: 80 },
  queue: { w: 160, h: 54 },
  reviewer: { w: 200, h: 56 },
  gap: 36,
  /** Between two nodes of the main line whose edge has a label: room for it in French. */
  labelGap: 112,
  rowGap: 22,
  /** Between the main line and the first row of a routing table. */
  columnTop: 50,
  queueGapX: 84,
  queueGapY: 20,
  reviewGap: 76,
  /** How far below the review line the Send back edge runs. */
  loopDrop: 36,
  /** Where the edges between the rows of a table run, from the table's left side. */
  chainInset: 28,
  /** Between parallel edges that would otherwise draw over each other. */
  lane: 10,
  /** From the main line to the first track of the run-again edges, clear of the section box. */
  trackTop: 24,
  /** Between two tracks of run-again edges: room for a label on each. */
  track: 20,
  /** How far inside its step, from the side it comes from, a run-again edge enters it. */
  entryInset: 14,
  /** Between a run-again edge's label and a bend of the edge, or an edge it passes. */
  labelInset: 6,
  /** Room beside a table, on a run-again edge's track, for the label of the edge leaving it. */
  jumpLabel: 110,
} as const;

/**
 * The width a label of `text` takes at the 12px the diagram draws it in, padding included.
 * An estimate a little wider than the text usually is, in English and in French.
 */
export const labelWidth = (text: string): number => text.length * 6.5 + 8;

/** The edges that run from a table's row to a step of the main line, along a track under it. */
const JUMP_KINDS: ReadonlySet<WorkflowEdge['kind']> = new Set(['rerun', 'override']);

/** A run-again edge's track under the main line, its lane beside its table, and where it enters its step. */
interface Jump {
  decision: string;
  target: string;
  rightward: boolean;
  labelled: boolean;
  /** 0 is the track nearest the main line. */
  track: number;
  /** 0 is the lane nearest the table. */
  lane: number;
  /** 0 enters the step furthest from the side the edge comes from. */
  entry: number;
}

/**
 * The track, lane and entry of each run-again edge, by edge id. Going right, an edge whose
 * table is further left takes a higher track and enters its step further left, and going
 * left the other way round, so that where two edges run side by side, neither rises across
 * the other's track.
 */
const placeJumps = (graph: WorkflowGraph, rowColumn: Map<string, { decision: string }>): Map<string, Jump> => {
  const position = new Map(graph.main.map((id, index) => [id, index]));
  const found = graph.edges.flatMap((edge) => {
    const decision = rowColumn.get(edge.from)?.decision;
    const at = decision === undefined ? undefined : position.get(decision);
    const to = position.get(edge.to);
    if (!JUMP_KINDS.has(edge.kind) || decision === undefined || at === undefined || to === undefined) return [];
    return [{ id: edge.id, decision, target: edge.to, at, to, rightward: to > at, labelled: Boolean(edge.label) }];
  });
  const ordered = [
    ...found.filter((jump) => jump.rightward).sort((a, b) => a.at - b.at || a.to - b.to),
    ...found.filter((jump) => !jump.rightward).sort((a, b) => b.at - a.at || b.to - a.to),
  ];
  return new Map(
    ordered.map((jump, track) => {
      const before = ordered.slice(0, track);
      const after = ordered.slice(track + 1);
      const sameSide = (other: (typeof ordered)[number]): boolean => other.rightward === jump.rightward;
      return [
        jump.id,
        {
          decision: jump.decision,
          target: jump.target,
          rightward: jump.rightward,
          labelled: jump.labelled,
          track,
          lane: before.filter((other) => sameSide(other) && other.decision === jump.decision).length,
          entry: after.filter((other) => sameSide(other) && other.target === jump.target).length,
        },
      ];
    }),
  );
};

type Size = { readonly w: number; readonly h: number };

const sizeOf = (node: WorkflowNode, hasColumn: boolean): Size => {
  if (node.kind === 'terminal') return SIZES.terminal;
  if (node.kind === 'hook') return SIZES.hook;
  if (node.kind === 'decision') return hasColumn ? { w: SIZES.row.w, h: SIZES.step.h } : SIZES.reviewer;
  if (node.kind === 'rule') return node.tall ? SIZES.tallRow : SIZES.row;
  if (node.kind === 'queue') return SIZES.queue;
  return node.wide ? SIZES.wide : SIZES.step;
};

const right = (box: Box): number => box.x + box.w;
const bottom = (box: Box): number => box.y + box.h;
const centreX = (box: Box): number => box.x + box.w / 2;
const centreY = (box: Box): number => box.y + box.h / 2;

/** The middle of the longest segment of a path, where a centred label sits. */
const middleOfLongest = (points: Point[]): { x: number; y: number } => {
  let best = { x: points[0][0], y: points[0][1], length: -1 };
  points.slice(1).forEach((point, index) => {
    const [x1, y1] = points[index];
    const length = Math.hypot(point[0] - x1, point[1] - y1);
    if (length > best.length) best = { x: (x1 + point[0]) / 2, y: (y1 + point[1]) / 2, length };
  });
  return { x: best.x, y: best.y };
};

/** A path through `points`, with consecutive repeats dropped. */
const path = (...points: Point[]): Point[] =>
  points.filter((point, index) => index === 0 || point[0] !== points[index - 1][0] || point[1] !== points[index - 1][1]);

/**
 * Where an edge from below enters a node of the main line: the middle of its bottom, or
 * for a decision with rows under it, the main line just before it, so the edge does not
 * cross the rows.
 */
const entryFromBelow = (box: Box, hasColumn: boolean, offset = 0): Point =>
  hasColumn ? [box.x - SIZES.gap / 2 + offset, centreY(box)] : [centreX(box) + offset, bottom(box)];

/** The stretches of [from, to] between the points in `cuts`, each kept `margin` clear of them. */
const stretches = (from: number, to: number, cuts: number[], margin: number): [number, number][] => {
  const result: [number, number][] = [];
  let start = from;
  [...cuts.filter((cut) => cut > from - margin && cut < to + margin).sort((a, b) => a - b), to + margin].forEach((cut) => {
    const end = Math.min(cut - margin, to);
    if (end > start) result.push([start, end]);
    start = Math.max(start, cut + margin);
  });
  return result;
};

/**
 * Where each node of `graph` goes, and the path of each of its edges. `widthOf` estimates
 * how wide an edge's label is drawn, for the labels placed to fit (`labelWidth` of its text);
 * without it, such a label takes the longest stretch there is.
 */
export const layoutWorkflow = (graph: WorkflowGraph, widthOf?: (edge: WorkflowEdge) => number): WorkflowLayout => {
  const nodes = new Map(graph.nodes.map((node) => [node.id, node]));
  const boxes: Record<string, Box> = {};
  const columnOf = new Map(graph.columns.map((column) => [column.decision, column]));
  const rowColumn = new Map(graph.columns.flatMap((column) => column.rows.map((row) => [row, column] as const)));
  const labelled = new Set(graph.edges.filter((edge) => edge.kind === 'flow' && edge.label).map((edge) => edge.from));
  const jumps = placeJumps(graph, rowColumn);
  // The lanes beside each table, right and left of it, where run-again edges rise, and the
  // room the gap there needs: a lane each, and room on a track for a label.
  const beside = (decision: string, rightward: boolean): { lanes: number; room: number } => {
    const leaving = [...jumps.values()].filter((jump) => jump.decision === decision && jump.rightward === rightward);
    return { lanes: leaving.length, room: leaving.some((jump) => jump.labelled) ? SIZES.jumpLabel : 0 };
  };

  // The main line. The gap after a table is wide enough for the lanes beside it and beside the next.
  const lineY = SIZES.pad + SIZES.sectionLabel + SIZES.step.h / 2;
  let x = SIZES.pad;
  const drawn = graph.main.filter((id) => nodes.has(id));
  drawn.forEach((id, index) => {
    const node = nodes.get(id)!;
    const size = sizeOf(node, columnOf.has(id));
    boxes[id] = { x, y: lineY - size.h / 2, w: size.w, h: size.h };
    const next = drawn[index + 1];
    const after = beside(id, true);
    const before = next ? beside(next, false) : { lanes: 0, room: 0 };
    const lanes = after.lanes + before.lanes;
    const room = lanes ? (lanes + 1) * SIZES.lane + after.room + before.room : 0;
    x += size.w + Math.max(labelled.has(id) ? SIZES.labelGap : SIZES.gap, room);
  });
  const lineBottom = lineY + SIZES.step.h / 2;
  // Where each run-again edge runs under the main line, above the rows of the tables.
  const trackY = (track: number): number => lineBottom + SIZES.trackTop + track * SIZES.track;

  const sectionBoxes = graph.section.map((id) => boxes[id]).filter(Boolean);
  const section: Box | null = sectionBoxes.length
    ? {
        x: Math.min(...sectionBoxes.map((box) => box.x)) - SIZES.sectionInset,
        y: SIZES.pad,
        w: Math.max(...sectionBoxes.map(right)) - Math.min(...sectionBoxes.map((box) => box.x)) + 2 * SIZES.sectionInset,
        h: lineBottom + SIZES.sectionInset - SIZES.pad,
      }
    : null;

  // The rows of each routing table, under its decision, below the run-again tracks.
  const columnTop = lineBottom + Math.max(SIZES.columnTop, SIZES.trackTop + jumps.size * SIZES.track);
  graph.columns.forEach((column) => {
    const decision = boxes[column.decision];
    if (!decision) return;
    let y = columnTop;
    column.rows.forEach((id) => {
      const node = nodes.get(id);
      const size = node ? sizeOf(node, false) : SIZES.row;
      boxes[id] = { x: decision.x, y, w: size.w, h: size.h };
      y += size.h + SIZES.rowGap;
    });
  });

  // The review queues, right of the rows that send to them, each level with its first row.
  const queueEdges = graph.edges.filter((edge) => edge.kind === 'queue' && boxes[edge.from]);
  const queueX = Math.max(0, ...queueEdges.map((edge) => right(boxes[edge.from]))) + SIZES.queueGapX;
  let queueFloor = columnTop;
  graph.queues.forEach((id) => {
    const first = queueEdges.find((edge) => edge.to === id);
    const level = first ? centreY(boxes[first.from]) - SIZES.queue.h / 2 : columnTop;
    const y = Math.max(level, queueFloor);
    boxes[id] = { x: queueX, y, w: SIZES.queue.w, h: SIZES.queue.h };
    queueFloor = y + SIZES.queue.h + SIZES.queueGapY;
  });
  const trunkX = queueX + SIZES.queue.w + 28;

  // The review, along the bottom: Apply Review Changes under the step it goes back to,
  // the reviewer under the table that holds documents, and Rejected right of it.
  const lowest = Math.max(lineBottom, ...Object.values(boxes).map(bottom));
  const reviewY = lowest + SIZES.reviewGap;
  const review = graph.review;
  if (review) {
    const holding = rowColumn.get(queueEdges[0]?.from ?? '');
    const holdingBox = holding ? boxes[holding.decision] : undefined;
    const reviewerX = (holdingBox ? centreX(holdingBox) : queueX + SIZES.queue.w / 2) - SIZES.reviewer.w / 2;
    boxes[review.reviewer] = { x: reviewerX, y: reviewY, w: SIZES.reviewer.w, h: SIZES.reviewer.h };
    const reviewerLine = reviewY + SIZES.reviewer.h / 2;
    boxes[review.rejected] = {
      x: reviewerX + SIZES.reviewer.w + SIZES.labelGap,
      y: reviewerLine - SIZES.terminal.h / 2,
      w: SIZES.terminal.w,
      h: SIZES.terminal.h,
    };
    const again = graph.edges.find((edge) => edge.kind === 'loop' && edge.from === review.apply);
    const againBox = again ? boxes[again.to] : undefined;
    const entryX = againBox && again ? entryFromBelow(againBox, columnOf.has(again.to))[0] : undefined;
    const applyNode = nodes.get(review.apply);
    const applySize = applyNode ? sizeOf(applyNode, false) : SIZES.step;
    const applyX = Math.min(
      entryX !== undefined ? entryX - applySize.w / 2 : reviewerX - SIZES.labelGap - applySize.w,
      reviewerX - SIZES.labelGap - applySize.w,
    );
    boxes[review.apply] = { x: applyX, y: reviewerLine - applySize.h / 2, w: applySize.w, h: applySize.h };
  }

  // The edges.
  let rerunLane = 0;
  const route = (edge: WorkflowEdge): EdgePath | null => {
    const from = boxes[edge.from];
    const to = boxes[edge.to];
    if (!from || !to) return null;
    const startCentre = (points: Point[]): EdgePath => ({
      id: edge.id,
      points,
      label: edge.label ? { ...middleOfLongest(points), align: 'middle' } : undefined,
    });

    if (edge.kind === 'flow') return startCentre(path([right(from), centreY(from)], [to.x, centreY(to)]));

    if (edge.kind === 'table') {
      const column = rowColumn.get(edge.to);
      const chainX = (column ? boxes[column.decision].x : from.x) + SIZES.chainInset;
      const points = path([chainX, bottom(from)], [chainX, to.y]);
      return { id: edge.id, points, label: edge.label ? { x: chainX + 8, y: (bottom(from) + to.y) / 2, align: 'start' } : undefined };
    }

    if (edge.kind === 'queue') {
      const lane = Math.min(right(from) + 16 + graph.queues.indexOf(edge.to) * SIZES.lane, to.x - 12);
      return { id: edge.id, points: path([right(from), centreY(from)], [lane, centreY(from)], [lane, centreY(to)], [to.x, centreY(to)]) };
    }

    const jump = jumps.get(edge.id);
    if (jump) {
      const laneX = jump.rightward ? right(from) + (jump.lane + 1) * SIZES.lane : from.x - (jump.lane + 1) * SIZES.lane;
      const y = trackY(jump.track);
      // Into a table's decision on the main line just before it, else up into the step.
      const inset = SIZES.entryInset + jump.entry * SIZES.lane;
      const [entryX, entryY]: Point = columnOf.has(edge.to)
        ? [to.x - (jump.entry + 1) * SIZES.lane, centreY(to)]
        : [jump.rightward ? Math.max(to.x + 6, right(to) - inset) : Math.min(right(to) - 6, to.x + inset), bottom(to)];
      const points = path(
        [jump.rightward ? right(from) : from.x, centreY(from)],
        [laneX, centreY(from)],
        [laneX, y],
        [entryX, y],
        [entryX, entryY],
      );
      // The label is placed on the track once every edge has its path.
      return { id: edge.id, points };
    }

    // A route for either kind when its row is not in a table drawn under the main line.
    if (edge.kind === 'rerun' || edge.kind === 'override') {
      rerunLane += 1;
      const [targetX, targetY] = entryFromBelow(to, columnOf.has(edge.to), rerunLane * SIZES.lane);
      const leaving = targetX < from.x ? from.x : right(from);
      return startCentre(path([leaving, centreY(from)], [targetX, centreY(from)], [targetX, targetY]));
    }

    if (edge.kind === 'review' && edge.from.startsWith('queue:')) {
      const above = to.y - 28;
      return {
        id: edge.id,
        points: path([right(from), centreY(from)], [trunkX, centreY(from)], [trunkX, above], [centreX(to), above], [centreX(to), to.y]),
      };
    }

    if (edge.kind === 'review') {
      return to.x > from.x
        ? startCentre(path([right(from), centreY(from)], [to.x, centreY(to)]))
        : startCentre(path([from.x, centreY(from)], [right(to), centreY(to)]));
    }

    // A loop back up into the main line: from Apply Review Changes straight up, and Send
    // back down, along the bottom and up into the step it starts at.
    if (review && edge.from === review.apply) {
      const [entryX, entryY] = entryFromBelow(to, columnOf.has(edge.to));
      const middle = (from.y + entryY) / 2;
      const points = path([centreX(from), from.y], [centreX(from), middle], [entryX, middle], [entryX, entryY]);
      // The label sits just above Apply Review Changes, in the gap under the lowest row,
      // where no routing table's rows reach.
      return { id: edge.id, points, label: edge.label ? { x: centreX(from) - 8, y: from.y - 18, align: 'end' } : undefined };
    }
    const drop = bottom(from) + SIZES.loopDrop;
    let [entryX, entryY] = entryFromBelow(to, columnOf.has(edge.to));
    // Send back runs up past Apply Review Changes: when that box stands under the step, the
    // edge enters the step further left.
    const apply = review ? boxes[review.apply] : undefined;
    if (apply && !columnOf.has(edge.to) && entryX >= apply.x - 8 && entryX <= right(apply) + 8) {
      entryX = Math.max(to.x + 8, apply.x - 16);
      entryY = bottom(to);
    }
    const points = path([centreX(from), bottom(from)], [centreX(from), drop], [entryX, drop], [entryX, entryY]);
    return { id: edge.id, points, label: edge.label ? { x: (centreX(from) + entryX) / 2, y: drop, align: 'middle' } : undefined };
  };
  const edges = graph.edges.map(route).filter((edge): edge is EdgePath => edge !== null);

  // The label of a run-again edge goes on its track, in the first stretch from the table that
  // no other edge crosses and that holds it, else in the longest, cut short to fit there.
  const labels = new Map(graph.edges.map((edge) => [edge.id, edge]));
  edges.forEach((placed) => {
    const edge = labels.get(placed.id);
    const jump = jumps.get(placed.id);
    if (!edge?.label || !jump) return;
    const [, , [laneX, y], [entryX]] = placed.points;
    const cuts = edges
      .filter((other) => other.id !== placed.id)
      .flatMap((other) =>
        other.points.slice(1).flatMap((end, index) => {
          const start = other.points[index];
          return start[0] === end[0] && Math.min(start[1], end[1]) < y && Math.max(start[1], end[1]) > y ? [start[0]] : [];
        }),
      );
    const inset = SIZES.labelInset;
    const free = stretches(Math.min(laneX, entryX) + inset, Math.max(laneX, entryX) - inset, cuts, inset);
    // From the table's side of the track: left to right for an edge going right.
    const fromTable = jump.rightward ? free : [...free].reverse();
    const wanted = widthOf?.(edge) ?? Infinity;
    const length = ([start, end]: [number, number]): number => end - start;
    const fits = fromTable.find((stretch) => length(stretch) >= wanted);
    const longest = fromTable.reduce<[number, number] | undefined>(
      (best, stretch) => (best && length(best) >= length(stretch) ? best : stretch),
      undefined,
    );
    const [first, last] = fits ?? longest ?? [Math.min(laneX, entryX), Math.max(laneX, entryX)];
    placed.label = jump.rightward
      ? { x: first, y, align: 'start', maxWidth: last - first }
      : { x: last, y, align: 'end', maxWidth: last - first };
  });

  const allPoints = edges.flatMap((edge) => edge.points);
  const width = Math.max(...Object.values(boxes).map(right), ...allPoints.map((point) => point[0])) + SIZES.pad;
  const height = Math.max(...Object.values(boxes).map(bottom), ...allPoints.map((point) => point[1])) + SIZES.pad + 12;
  return { width, height, boxes, section, edges };
};
