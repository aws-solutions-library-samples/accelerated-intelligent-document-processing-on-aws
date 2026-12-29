// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useMemo, useState } from 'react';
import { Box, Alert, SpaceBetween, Badge } from '@cloudscape-design/components';
import { FormattedMessage, defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { X_AWS_IDP_DOCUMENT_TYPE } from '../../constants/schemaConstants';
import {
  colorBackgroundContainerContent,
  colorBorderDividerDefault,
  colorBorderDividerSecondary,
  colorBorderItemSelected,
  colorTextBodyDefault,
  colorTextBodySecondary,
} from '@cloudscape-design/design-tokens';

const messages = defineMessages<{
  arrayOfClass: { readonly className: string };
  arrayOfType: { readonly type: string };
  arrayOfItem: NoMessageValues;
  moreAttributes: { readonly count: number };
  empty: NoMessageValues;
  legend: { readonly code: MessageTag };
  noRelationships: NoMessageValues;
  ariaLabel: NoMessageValues;
  documentType: NoMessageValues;
  sharedClass: NoMessageValues;
  unreferenced: { readonly names: string };
}>({
  arrayOfClass: {
    id: 'schemaBuilder.diagram.arrayOfClass',
    defaultMessage: 'array[{className}]',
    description:
      'Type shown at the right of an attribute row of a class box in the schema diagram, for a list of another class. {className} is the class name, shown as stored.',
  },
  arrayOfType: {
    id: 'schemaBuilder.diagram.arrayOfType',
    defaultMessage: 'array[{type}]',
    description:
      'Type shown at the right of an attribute row of a class box in the schema diagram, for a list of a simple type. {type} is the JSON Schema type of the items, shown as stored (such as string).',
  },
  arrayOfItem: {
    id: 'schemaBuilder.diagram.arrayOfItem',
    defaultMessage: 'array[item]',
    description:
      'Type shown at the right of an attribute row of a class box in the schema diagram, for a list whose item type is not declared. The word in brackets stands for the unknown item type.',
  },
  moreAttributes: {
    id: 'schemaBuilder.diagram.moreAttributes',
    defaultMessage: '… +{count, number} more',
    description:
      'Last row of a class box in the schema diagram when the class has more attributes than the box shows. {count} is how many are not shown. The row is cut when it is too long for the box.',
  },
  empty: {
    id: 'schemaBuilder.diagram.empty',
    defaultMessage: 'Add classes and attributes to see the entity-relationship diagram.',
    description: 'Shown in the Diagram tab of the schema builder preview when there is no class yet.',
  },
  legend: {
    id: 'schemaBuilder.diagram.legend',
    defaultMessage:
      'Document types and the classes they reference via <code>$ref</code>. Solid arrow = single object, dashed arrow = array/list. Click a class to open it.',
    description:
      'Explanation above the schema diagram. $ref is the JSON Schema keyword for a reference, shown in code type; it stays as it is.',
  },
  noRelationships: {
    id: 'schemaBuilder.diagram.noRelationships',
    defaultMessage:
      'No relationships between classes yet. Reference a shared class from an attribute (object or array) to see connections here.',
    description: 'Notice above the schema diagram when no class refers to another class.',
  },
  ariaLabel: {
    id: 'schemaBuilder.diagram.ariaLabel',
    defaultMessage: 'Schema entity-relationship diagram',
    description: 'Screen reader label of the schema diagram, a picture of the classes and the references between them.',
  },
  documentType: {
    id: 'schemaBuilder.diagram.documentType',
    defaultMessage: 'Document type',
    description: 'Legend badge under the schema diagram for the classes that are document types (blue header).',
  },
  sharedClass: {
    id: 'schemaBuilder.diagram.sharedClass',
    defaultMessage: 'Shared class',
    description: 'Legend badge under the schema diagram for the shared classes that document types refer to (grey header).',
  },
  unreferenced: {
    id: 'schemaBuilder.diagram.unreferenced',
    defaultMessage: 'Unreferenced shared classes: {names}',
    description:
      'Legend line under the schema diagram naming the shared classes that no class refers to. {names} is their names, shown as stored, separated by commas.',
  },
});

const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;

// A dependency-free entity-relationship diagram of the schema: each class is a
// node listing its attributes; $ref / items.$ref relationships are drawn as
// labelled edges (single object vs array-of). Layout is a simple layered
// (Sugiyama-lite) placement — document types on the left, referenced shared
// classes in subsequent columns by reference depth. Rendered as inline SVG so
// no charting/graph library is required.

interface DiagramAttribute {
  type?: string;
  $ref?: string;
  items?: { $ref?: string; type?: string };
  [key: string]: unknown;
}

interface DiagramClass {
  id: string;
  name: string;
  [X_AWS_IDP_DOCUMENT_TYPE]?: unknown;
  attributes?: {
    properties?: Record<string, DiagramAttribute>;
    required?: string[];
  };
  [key: string]: unknown;
}

interface SchemaDiagramProps {
  classes: DiagramClass[];
  selectedClassId?: string | null;
  onSelectClass?: ((classId: string) => void) | null;
}

// Resolve a "#/$defs/Name" ref to just "Name".
const refToName = (ref: string | undefined): string | null => {
  if (!ref) return null;
  const parts = ref.split('/');
  return parts[parts.length - 1] || null;
};

interface Edge {
  fromId: string;
  toName: string;
  attribute: string;
  kind: 'object' | 'array';
}

// Layout constants.
const NODE_WIDTH = 220;
const HEADER_HEIGHT = 34;
const ROW_HEIGHT = 20;
const NODE_VGAP = 28;
const COL_HGAP = 90;
const PADDING = 24;
const MAX_ATTR_ROWS = 12; // cap visible attribute rows per node to keep it readable

const SchemaDiagram = ({ classes, selectedClassId = null, onSelectClass = null }: SchemaDiagramProps): React.JSX.Element => {
  const intl = useIntl();
  const [hoveredId, setHoveredId] = useState<string | null>(null);

  const { nodes, edges, width, height, unreferenced } = useMemo(() => {
    const byName = new Map<string, DiagramClass>();
    classes.forEach((c) => byName.set(c.name, c));

    // Collect edges from every class's attributes.
    const allEdges: Edge[] = [];
    classes.forEach((cls) => {
      const props = cls.attributes?.properties || {};
      Object.entries(props).forEach(([attrName, attr]) => {
        const objRef = refToName(attr.$ref);
        const arrRef = refToName(attr.items?.$ref);
        if (objRef && byName.has(objRef)) {
          allEdges.push({ fromId: cls.id, toName: objRef, attribute: attrName, kind: 'object' });
        } else if (arrRef && byName.has(arrRef)) {
          allEdges.push({ fromId: cls.id, toName: arrRef, attribute: attrName, kind: 'array' });
        }
      });
    });

    // Assign columns by reference depth from document types (BFS). Document
    // types start at column 0; a class referenced by a column-N class sits at
    // column N+1 (max, so it's to the right of everything that references it).
    const colByName = new Map<string, number>();
    const docTypes = classes.filter((c) => c[X_AWS_IDP_DOCUMENT_TYPE]);
    const roots = docTypes.length > 0 ? docTypes : classes.slice(0, 1);
    roots.forEach((r) => colByName.set(r.name, 0));

    // Iteratively push referenced classes to the right of their referrers.
    // Bounded iterations guard against cycles.
    for (let iter = 0; iter < classes.length + 2; iter += 1) {
      let changed = false;
      allEdges.forEach((e) => {
        const from = classes.find((c) => c.id === e.fromId);
        if (!from) return;
        const fromCol = colByName.get(from.name) ?? 0;
        const want = fromCol + 1;
        const cur = colByName.get(e.toName);
        if (cur === undefined || want > cur) {
          colByName.set(e.toName, want);
          changed = true;
        }
      });
      if (!changed) break;
    }

    // Any class never placed (orphan shared class) goes in its own far column.
    const maxCol = Math.max(0, ...Array.from(colByName.values()));
    const unreferencedNames: string[] = [];
    classes.forEach((c) => {
      if (!colByName.has(c.name)) {
        colByName.set(c.name, maxCol + 1);
        if (!c[X_AWS_IDP_DOCUMENT_TYPE]) unreferencedNames.push(c.name);
      }
    });

    // Group classes by column, then stack vertically within each column.
    const columns = new Map<number, DiagramClass[]>();
    classes.forEach((c) => {
      const col = colByName.get(c.name) ?? 0;
      if (!columns.has(col)) columns.set(col, []);
      columns.get(col)!.push(c);
    });

    const nodeLayout = new Map<
      string,
      { cls: DiagramClass; x: number; y: number; w: number; h: number; attrRows: { name: string; badge: string }[] }
    >();

    const sortedCols = Array.from(columns.keys()).sort((a, b) => a - b);
    let maxColHeight = 0;
    sortedCols.forEach((col) => {
      const colClasses = columns.get(col)!;
      let y = PADDING;
      colClasses.forEach((cls) => {
        const props = cls.attributes?.properties || {};
        const entries = Object.entries(props).slice(0, MAX_ATTR_ROWS);
        const attrRows = entries.map(([name, attr]) => {
          let badge = attr.type || 'string';
          const objRef = refToName(attr.$ref);
          const arrRef = refToName(attr.items?.$ref);
          if (objRef) badge = objRef;
          else if (arrRef) badge = intl.formatMessage(messages.arrayOfClass, { className: arrRef });
          else if (attr.type === 'array') {
            badge = attr.items?.type
              ? intl.formatMessage(messages.arrayOfType, { type: attr.items.type })
              : intl.formatMessage(messages.arrayOfItem);
          }
          return { name, badge };
        });
        const hiddenCount = Object.keys(props).length - entries.length;
        if (hiddenCount > 0) {
          attrRows.push({ name: intl.formatMessage(messages.moreAttributes, { count: hiddenCount }), badge: '' });
        }
        const h = HEADER_HEIGHT + Math.max(1, attrRows.length) * ROW_HEIGHT + 8;
        const x = PADDING + col * (NODE_WIDTH + COL_HGAP);
        nodeLayout.set(cls.id, { cls, x, y, w: NODE_WIDTH, h, attrRows });
        y += h + NODE_VGAP;
      });
      maxColHeight = Math.max(maxColHeight, y);
    });

    const totalWidth = PADDING * 2 + (sortedCols.length > 0 ? sortedCols[sortedCols.length - 1] : 0) * (NODE_WIDTH + COL_HGAP) + NODE_WIDTH;

    return {
      nodes: Array.from(nodeLayout.values()),
      edges: allEdges.map((e) => {
        const from = nodeLayout.get(e.fromId);
        const toCls = classes.find((c) => c.name === e.toName);
        const to = toCls ? nodeLayout.get(toCls.id) : undefined;
        return { edge: e, from, to };
      }),
      width: Math.max(totalWidth, 400),
      height: Math.max(maxColHeight + PADDING, 200),
      unreferenced: unreferencedNames,
    };
  }, [classes, intl]);

  if (classes.length === 0) {
    return (
      <Box textAlign="center" padding="xxl">
        <Alert type="info">{intl.formatMessage(messages.empty)}</Alert>
      </Box>
    );
  }

  const hasEdges = edges.some((e) => e.from && e.to);

  return (
    <SpaceBetween size="s">
      <Box color="text-body-secondary" fontSize="body-s">
        <FormattedMessage {...messages.legend} values={{ code }} />
      </Box>
      {!hasEdges && <Alert type="info">{intl.formatMessage(messages.noRelationships)}</Alert>}
      <div
        style={{ overflow: 'auto', maxHeight: 'calc(100vh - 360px)', border: `1px solid ${colorBorderDividerSecondary}`, borderRadius: 8 }}
      >
        <svg width={width} height={height} role="img" aria-label={intl.formatMessage(messages.ariaLabel)} style={{ display: 'block' }}>
          <defs>
            <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 0 L 10 5 L 0 10 z" style={{ fill: colorTextBodySecondary }} />
            </marker>
          </defs>

          {/* Edges (drawn first so nodes paint on top) */}
          {edges.map(({ edge, from, to }, i) => {
            if (!from || !to) return null;
            const x1 = from.x + from.w;
            const y1 = from.y + HEADER_HEIGHT / 2;
            const x2 = to.x;
            const y2 = to.y + HEADER_HEIGHT / 2;
            const midX = (x1 + x2) / 2;
            const path = `M ${x1} ${y1} C ${midX} ${y1}, ${midX} ${y2}, ${x2} ${y2}`;
            const active = hoveredId === from.cls.id || hoveredId === to.cls.id;
            return (
              // eslint-disable-next-line react/no-array-index-key
              <g key={`edge-${i}`}>
                <path
                  d={path}
                  fill="none"
                  style={{ stroke: active ? colorBorderItemSelected : colorTextBodySecondary }}
                  strokeWidth={active ? 2 : 1.25}
                  strokeDasharray={edge.kind === 'array' ? '5 4' : undefined}
                  markerEnd="url(#arrow)"
                />
                <text x={midX} y={(y1 + y2) / 2 - 4} fontSize="10" style={{ fill: colorTextBodySecondary }} textAnchor="middle">
                  {edge.attribute}
                </text>
              </g>
            );
          })}

          {/* Nodes */}
          {nodes.map(({ cls, x, y, w, h, attrRows }) => {
            const isDocType = Boolean(cls[X_AWS_IDP_DOCUMENT_TYPE]);
            const isSelected = cls.id === selectedClassId;
            const headerFill = isDocType ? '#0972d3' : '#414d5c';
            return (
              <g
                key={cls.id}
                transform={`translate(${x}, ${y})`}
                style={{ cursor: onSelectClass ? 'pointer' : 'default' }}
                onClick={() => onSelectClass?.(cls.id)}
                onMouseEnter={() => setHoveredId(cls.id)}
                onMouseLeave={() => setHoveredId(null)}
              >
                <rect
                  width={w}
                  height={h}
                  rx={6}
                  style={{
                    fill: colorBackgroundContainerContent,
                    stroke: isSelected ? colorBorderItemSelected : colorBorderDividerDefault,
                  }}
                  strokeWidth={isSelected ? 2.5 : 1}
                />
                <rect width={w} height={HEADER_HEIGHT} rx={6} fill={headerFill} />
                <rect y={HEADER_HEIGHT - 6} width={w} height={6} fill={headerFill} />
                <text x={10} y={HEADER_HEIGHT / 2 + 4} fontSize="13" fontWeight="bold" fill="#ffffff">
                  {cls.name.length > 26 ? `${cls.name.slice(0, 25)}…` : cls.name}
                </text>
                {attrRows.map((row, ri) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <g key={`${cls.id}-row-${ri}`} transform={`translate(0, ${HEADER_HEIGHT + ri * ROW_HEIGHT})`}>
                    <text x={10} y={ROW_HEIGHT / 2 + 8} fontSize="11" style={{ fill: colorTextBodyDefault }}>
                      {row.name.length > 20 ? `${row.name.slice(0, 19)}…` : row.name}
                    </text>
                    {row.badge && (
                      <text x={w - 10} y={ROW_HEIGHT / 2 + 8} fontSize="10" style={{ fill: colorTextBodySecondary }} textAnchor="end">
                        {row.badge.length > 16 ? `${row.badge.slice(0, 15)}…` : row.badge}
                      </text>
                    )}
                  </g>
                ))}
              </g>
            );
          })}
        </svg>
      </div>
      <Box fontSize="body-s" color="text-body-secondary">
        <SpaceBetween direction="horizontal" size="xs">
          <Badge color="blue">{intl.formatMessage(messages.documentType)}</Badge>
          <Badge color="grey">{intl.formatMessage(messages.sharedClass)}</Badge>
          {unreferenced.length > 0 && <span>{intl.formatMessage(messages.unreferenced, { names: unreferenced.join(', ') })}</span>}
        </SpaceBetween>
      </Box>
    </SpaceBetween>
  );
};

export default React.memo(SchemaDiagram);
