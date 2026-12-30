// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Draws a workflow graph (workflow-graph.ts) where workflow-layout.ts places it. The
// shapes and edges are SVG. The text of each node is HTML on top, so a long name is cut
// short with an ellipsis and stays whole for a screen reader and in the tooltip. A node
// that opens something is a button, in the order the graph lists the nodes. The edges and
// their labels are hidden from screen readers, which read a list of the connections
// instead, hidden from view. A run-again edge's label that does not fit where it is placed
// is cut short, with its whole text on hover.
import React, { useId, useMemo } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import type { WorkflowGraph, WorkflowNodeKind, WorkflowTarget } from './workflow-graph';
import { labelWidth, layoutWorkflow, type Box } from './workflow-layout';
import './WorkflowDiagram.css';

const messages = defineMessages<{
  diagramLabel: NoMessageValues;
  forEachSection: NoMessageValues;
  legendLabel: NoMessageValues;
  legendStep: NoMessageValues;
  legendDisabled: NoMessageValues;
  legendHook: NoMessageValues;
  legendDecision: NoMessageValues;
  legendQueue: NoMessageValues;
  legendOverride: NoMessageValues;
  connectionsLabel: NoMessageValues;
  connection: { readonly from: string; readonly to: string };
  connectionLabelled: { readonly from: string; readonly to: string; readonly label: string };
  connectionDisabled: { readonly connection: string };
}>({
  diagramLabel: {
    id: 'configuration.workflow.diagramLabel',
    defaultMessage: 'Document Flow when Processing',
    description: 'Accessible name of the diagram on the Workflow tab of a configuration profile. Read by screen readers.',
  },
  forEachSection: {
    id: 'configuration.workflow.forEachSection',
    defaultMessage: 'Once per section',
    description: 'Label of the box around the steps on the Workflow tab that run once for each section of a document.',
  },
  legendLabel: {
    id: 'configuration.workflow.legendLabel',
    defaultMessage: 'Legend',
    description: 'Accessible name of the legend under the diagram on the Workflow tab. Read by screen readers.',
  },
  legendStep: {
    id: 'configuration.workflow.legendStep',
    defaultMessage: 'Step',
    description: 'Legend of the diagram on the Workflow tab: the shape of a processing step.',
  },
  legendDisabled: {
    id: 'configuration.workflow.legendDisabled',
    defaultMessage: 'Disabled',
    description: 'Legend of the diagram on the Workflow tab, shown while Show disabled is on: the dashed shape of something that is off.',
  },
  legendHook: {
    id: 'configuration.workflow.legendHook',
    defaultMessage: 'Pipeline hook',
    description: 'Legend of the diagram on the Workflow tab: the blue shape of a pipeline hook, a Lambda function that runs after a step.',
  },
  legendDecision: {
    id: 'configuration.workflow.legendDecision',
    defaultMessage: 'Decision',
    description: 'Legend of the diagram on the Workflow tab: the six-sided shape of a decision, such as a routing table.',
  },
  legendQueue: {
    id: 'configuration.workflow.legendQueue',
    defaultMessage: 'Review queue',
    description: 'Legend of the diagram on the Workflow tab: the shape of a review queue.',
  },
  legendOverride: {
    id: 'configuration.workflow.legendOverride',
    defaultMessage: 'Settings changed',
    description:
      'Legend of the diagram on the Workflow tab, shown when a routing rule overrides settings: the dotted arrow from the rule to a later step whose settings it changes.',
  },
  connectionsLabel: {
    id: 'configuration.workflow.connectionsLabel',
    defaultMessage: 'Connections',
    description:
      'Accessible name of the list of the arrows of the diagram on the Workflow tab, which screen readers read in place of the drawing.',
  },
  connection: {
    id: 'configuration.workflow.connection',
    defaultMessage: '{from} to {to}',
    description:
      'One arrow of the diagram on the Workflow tab, for screen readers. {from} and {to} are the names of the boxes it joins, such as OCR and Classification.',
  },
  connectionLabelled: {
    id: 'configuration.workflow.connectionLabelled',
    defaultMessage: '{from} to {to}: {label}',
    description:
      'One arrow of the diagram on the Workflow tab that has a label, for screen readers. {from} and {to} are the names of the boxes it joins, {label} what the arrow says, such as No review.',
  },
  connectionDisabled: {
    id: 'configuration.workflow.connectionDisabled',
    defaultMessage: '{connection} (disabled)',
    description: 'One arrow of the diagram on the Workflow tab that is off, for screen readers. {connection} is the arrow, as From to To.',
  },
});

/** The corner cut of a decision's six-sided shape, at most a quarter of its width. */
const POINT = 14;

/** A class attribute from class names, leaving out the ones that are off. */
const classes = (...names: (string | false)[]): string => names.filter(Boolean).join(' ');

const shapeClass = (kind: WorkflowNodeKind, disabled: boolean): string =>
  classes('workflow-shape', `workflow-shape-${kind}`, disabled && 'workflow-disabled');

/** The SVG outline of a node. */
const NodeShape = ({ kind, box, disabled }: { kind: WorkflowNodeKind; box: Box; disabled: boolean }): React.JSX.Element => {
  const { x, y, w, h } = box;
  const className = shapeClass(kind, disabled);
  if (kind === 'decision') {
    const cut = Math.min(POINT, w / 4);
    const d = `M${x + cut},${y} H${x + w - cut} L${x + w},${y + h / 2} L${x + w - cut},${y + h} H${x + cut} L${x},${y + h / 2} Z`;
    return <path d={d} className={className} />;
  }
  if (kind === 'queue') {
    return (
      <g>
        <rect x={x} y={y} width={w} height={h} rx={4} className={className} />
        <line x1={x + 8} y1={y + 6} x2={x + 8} y2={y + h - 6} className={className} />
      </g>
    );
  }
  const radius = { terminal: h / 2, step: 8, hook: 6, rule: 4 }[kind];
  return <rect x={x} y={y} width={w} height={h} rx={radius} className={className} />;
};

/** The text of a node: its title and the lines under it, and for a table row its outcome beside the title. */
const NodeText = ({
  kind,
  lines,
}: {
  kind: WorkflowNodeKind;
  lines: { title: string; details: string[]; outcome?: string };
}): React.JSX.Element => (
  <>
    {kind === 'rule' ? (
      <span className="workflow-node-row">
        <span className="workflow-node-title workflow-line">{lines.title}</span>
        {lines.outcome && <span className="workflow-node-outcome workflow-line">{lines.outcome}</span>}
      </span>
    ) : (
      <span className="workflow-node-title workflow-line">{lines.title}</span>
    )}
    {lines.details.map((line, index) => (
      // eslint-disable-next-line react/no-array-index-key -- the lines of one node, in a fixed order
      <span key={index} className="workflow-node-detail workflow-line">
        {line}
      </span>
    ))}
  </>
);

interface WorkflowDiagramProps {
  graph: WorkflowGraph;
  /** Called with what a node opens when it is clicked; a node without a target is not a button. */
  onOpen?: (target: WorkflowTarget) => void;
}

const WorkflowDiagram = ({ graph, onOpen }: WorkflowDiagramProps): React.JSX.Element => {
  const intl = useIntl();
  // An id usable in url(#...), unique to this diagram.
  const markerPrefix = `workflow-${useId().replace(/[^a-zA-Z0-9-]/g, '')}`;
  // Labels placed to fit are placed for their text in the language shown.
  const layout = useMemo(() => layoutWorkflow(graph, (edge) => labelWidth(edge.label?.(intl) ?? '')), [graph, intl]);
  const disabledEdges = new Set(graph.edges.filter((edge) => edge.disabled).map((edge) => edge.id));
  const overrideEdges = new Set(graph.edges.filter((edge) => edge.kind === 'override').map((edge) => edge.id));
  const edgeLabels = new Map(graph.edges.map((edge) => [edge.id, edge.label]));
  // What each drawn edge joins, in words, for a screen reader.
  const titles = new Map(graph.nodes.map((node) => [node.id, node.title]));
  const edgeById = new Map(graph.edges.map((edge) => [edge.id, edge]));
  const connections = layout.edges.flatMap((drawn) => {
    const edge = edgeById.get(drawn.id);
    const from = edge && titles.get(edge.from);
    const to = edge && titles.get(edge.to);
    if (!edge || !from || !to) return [];
    const names = { from: from(intl), to: to(intl) };
    const connection = edge.label
      ? intl.formatMessage(messages.connectionLabelled, { ...names, label: edge.label(intl) })
      : intl.formatMessage(messages.connection, names);
    return [{ id: edge.id, text: edge.disabled ? intl.formatMessage(messages.connectionDisabled, { connection }) : connection }];
  });

  return (
    <div className="workflow-diagram" role="group" aria-label={intl.formatMessage(messages.diagramLabel)}>
      <div className="workflow-canvas" style={{ width: layout.width, height: layout.height }}>
        <svg width={layout.width} height={layout.height} aria-hidden="true" className="workflow-svg">
          <defs>
            <marker id={`${markerPrefix}-arrow`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0,0 L10,5 L0,10 z" className="workflow-arrow" />
            </marker>
            <marker id={`${markerPrefix}-arrow-muted`} viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
              <path d="M0,0 L10,5 L0,10 z" className="workflow-arrow workflow-disabled" />
            </marker>
          </defs>
          {layout.section && (
            <rect
              x={layout.section.x}
              y={layout.section.y}
              width={layout.section.w}
              height={layout.section.h}
              rx={8}
              className="workflow-section"
            />
          )}
          {layout.edges.map((edge) => {
            const muted = disabledEdges.has(edge.id);
            return (
              <polyline
                key={edge.id}
                points={edge.points.map((point) => point.join(',')).join(' ')}
                className={classes('workflow-edge', overrideEdges.has(edge.id) && 'workflow-edge-override', muted && 'workflow-disabled')}
                markerEnd={`url(#${markerPrefix}-arrow${muted ? '-muted' : ''})`}
              />
            );
          })}
          {graph.nodes.map((node) => {
            const box = layout.boxes[node.id];
            return box ? <NodeShape key={node.id} kind={node.kind} box={box} disabled={node.disabled} /> : null;
          })}
        </svg>

        {layout.section && (
          <span className="workflow-section-label" style={{ left: layout.section.x + 10, top: layout.section.y + 6 }}>
            <FormattedMessage {...messages.forEachSection} />
          </span>
        )}

        {layout.edges.map((edge) => {
          const label = edgeLabels.get(edge.id);
          if (!label || !edge.label) return null;
          const text = label(intl);
          const { maxWidth } = edge.label;
          // A label with a width to keep to is cut short there, and shows its whole text on hover.
          return (
            <span
              key={edge.id}
              aria-hidden="true"
              className={classes(
                'workflow-edge-label',
                `workflow-edge-label-${edge.label.align}`,
                maxWidth !== undefined && 'workflow-edge-label-fit',
              )}
              style={{ left: edge.label.x, top: edge.label.y, maxWidth }}
              title={maxWidth !== undefined ? text : undefined}
            >
              {text}
            </span>
          );
        })}

        {graph.nodes.map((node) => {
          const box = layout.boxes[node.id];
          if (!box) return null;
          const lines = {
            title: node.title(intl),
            details: node.details.map((line) => line(intl)),
            outcome: node.outcome?.(intl),
          };
          const parts = [lines.title, lines.outcome, ...lines.details].filter(Boolean);
          const tooltip = parts.join('\n');
          const roomy = node.kind !== 'rule' && lines.details.length <= 1;
          const className = classes(
            'workflow-node',
            `workflow-node-${node.kind}`,
            roomy && 'workflow-node-roomy',
            Boolean(node.tall) && 'workflow-node-tall',
            node.disabled && 'workflow-disabled',
          );
          const style = { left: box.x, top: box.y, width: box.w, height: box.h };
          const { target } = node;
          return target && onOpen ? (
            <button
              key={node.id}
              type="button"
              className={className}
              style={style}
              title={tooltip}
              aria-label={parts.join(', ')}
              onClick={() => onOpen(target)}
            >
              <NodeText kind={node.kind} lines={lines} />
            </button>
          ) : (
            <div key={node.id} className={className} style={style} title={tooltip}>
              <NodeText kind={node.kind} lines={lines} />
            </div>
          );
        })}
      </div>
      <ul className="workflow-connections" aria-label={intl.formatMessage(messages.connectionsLabel)}>
        {connections.map((connection) => (
          <li key={connection.id}>{connection.text}</li>
        ))}
      </ul>
    </div>
  );
};

/**
 * The shapes the diagram uses, with what each means. The disabled shape only while disabled
 * items are shown, and the override arrow only when the diagram has one.
 */
export const WorkflowLegend = ({
  showDisabled,
  showOverride = false,
}: {
  showDisabled: boolean;
  showOverride?: boolean;
}): React.JSX.Element => {
  const intl = useIntl();
  const box: Box = { x: 1, y: 1, w: 34, h: 16 };
  const items: { key: string; kind: WorkflowNodeKind; disabled: boolean; label: string }[] = [
    { key: 'step', kind: 'step', disabled: false, label: intl.formatMessage(messages.legendStep) },
    ...(showDisabled
      ? [{ key: 'disabled', kind: 'step' as const, disabled: true, label: intl.formatMessage(messages.legendDisabled) }]
      : []),
    { key: 'hook', kind: 'hook', disabled: false, label: intl.formatMessage(messages.legendHook) },
    { key: 'decision', kind: 'decision', disabled: false, label: intl.formatMessage(messages.legendDecision) },
    { key: 'queue', kind: 'queue', disabled: false, label: intl.formatMessage(messages.legendQueue) },
  ];
  return (
    <ul className="workflow-legend" aria-label={intl.formatMessage(messages.legendLabel)}>
      {items.map((item) => (
        <li key={item.key} className="workflow-legend-item">
          <svg width={36} height={18} aria-hidden="true">
            <NodeShape kind={item.kind} box={item.kind === 'decision' ? { ...box, x: 4, w: 28 } : box} disabled={item.disabled} />
          </svg>
          <span>{item.label}</span>
        </li>
      ))}
      {showOverride && (
        <li key="override" className="workflow-legend-item">
          <svg width={36} height={18} aria-hidden="true">
            <line x1={2} y1={9} x2={34} y2={9} className="workflow-edge workflow-edge-override" />
          </svg>
          <span>{intl.formatMessage(messages.legendOverride)}</span>
        </li>
      )}
    </ul>
  );
};

export default WorkflowDiagram;
