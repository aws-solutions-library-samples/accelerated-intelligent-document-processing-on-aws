import React, { useMemo, useState } from 'react';
import { Box, SpaceBetween, Header, Button, Badge, Icon, Container, StatusIndicator } from '@cloudscape-design/components';
import { FormattedMessage, defineMessages, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
  type ScreenReaderInstructions,
} from '@dnd-kit/core';
import { SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy, useSortable } from '@dnd-kit/sortable';
import { CSS } from '@dnd-kit/utilities';
import { getTypeColor, getTypeBadgeText } from './utils/badgeHelpers';
import { findingFor, specificityFlag, specificityMessages, type PolicyRuleFindings, type SpecificityFlag } from './utils/specificity';
import { X_AWS_IDP_SPECIFICITY_REVIEWED } from '../../constants/schemaConstants';
import {
  colorBackgroundItemSelected,
  colorBorderDividerDefault,
  colorBorderItemSelected,
  colorTextBodySecondary,
} from '@cloudscape-design/design-tokens';
import { useSchemaBuilderReadOnly } from '../../contexts/schema-builder-read-only';

const messages = defineMessages<{
  readOnlyAttributes: NoMessageValues;
  readOnlyRules: NoMessageValues;
  badgeRequired: NoMessageValues;
  badgeReadOnly: NoMessageValues;
  badgeWriteOnly: NoMessageValues;
  badgeDeprecated: NoMessageValues;
  badgeConst: NoMessageValues;
  badgeEnum: NoMessageValues;
  badgeIfThen: NoMessageValues;
  schemaCount: { readonly count: number };
  conditional: { readonly hasElse: string; readonly strong: MessageTag };
  collapseDetails: NoMessageValues;
  expandDetails: NoMessageValues;
  remove: { readonly name: string };
  heading: { readonly kind: string; readonly count: number };
  noClassSelected: NoMessageValues;
  noClassSelectedBody: { readonly kind: string };
  editDescription: { readonly kind: string };
  noneDefined: { readonly kind: string };
  addFirst: { readonly kind: string };
  dragInstructions: { readonly kind: string };
  roleDescription: { readonly kind: string };
  dragHandleLabel: { readonly kind: string; readonly name: string };
  dragStart: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
  dragOver: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
  dragOverNowhere: { readonly kind: string; readonly name: string };
  dragEndMoved: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
  dragEndSame: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
  dragEndNowhere: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
  dragCancel: { readonly kind: string; readonly name: string; readonly position: number; readonly total: number };
}>({
  readOnlyAttributes: {
    id: 'schemaBuilder.canvas.readOnlyAttributes',
    defaultMessage: 'Click an attribute to view its properties, or click the expand arrow to preview nested content.',
    description:
      'Description under the Attributes heading of the Document Schema editor when the configuration profile is read-only, so attributes cannot be changed or reordered.',
  },
  readOnlyRules: {
    id: 'schemaBuilder.canvas.readOnlyRules',
    defaultMessage: 'Click a rule to view its properties, or click the expand arrow to preview nested content.',
    description:
      'Description under the Rules heading of the Policy Schema editor when the configuration profile is read-only, so rules cannot be changed or reordered.',
  },
  badgeRequired: {
    id: 'schemaBuilder.canvas.badgeRequired',
    defaultMessage: 'required',
    description:
      'Badge beside an attribute or rule in the schema builder list: it is listed in the required keyword of its class, so the value must be present.',
  },
  badgeReadOnly: {
    id: 'schemaBuilder.canvas.badgeReadOnly',
    defaultMessage: 'read-only',
    description: 'Badge beside an attribute or rule in the schema builder list: its JSON Schema readOnly keyword is set.',
  },
  badgeWriteOnly: {
    id: 'schemaBuilder.canvas.badgeWriteOnly',
    defaultMessage: 'write-only',
    description: 'Badge beside an attribute or rule in the schema builder list: its JSON Schema writeOnly keyword is set.',
  },
  badgeDeprecated: {
    id: 'schemaBuilder.canvas.badgeDeprecated',
    defaultMessage: 'deprecated',
    description: 'Badge beside an attribute or rule in the schema builder list: its JSON Schema deprecated keyword is set.',
  },
  badgeConst: {
    id: 'schemaBuilder.canvas.badgeConst',
    defaultMessage: 'const',
    description:
      'Badge beside an attribute or rule in the schema builder list: it has a fixed value (the JSON Schema const keyword), on the attribute or on the items of a list.',
  },
  badgeEnum: {
    id: 'schemaBuilder.canvas.badgeEnum',
    defaultMessage: 'enum',
    description:
      'Badge beside an attribute or rule in the schema builder list: its value must be one of a list (the JSON Schema enum keyword), on the attribute or on the items of a list.',
  },
  badgeIfThen: {
    id: 'schemaBuilder.canvas.badgeIfThen',
    defaultMessage: 'if/then',
    description:
      'Badge beside an attribute or rule in the schema builder list: it has a condition (the JSON Schema if, then and else keywords).',
  },
  schemaCount: {
    id: 'schemaBuilder.canvas.schemaCount',
    defaultMessage: '{count, plural, one {# schema} other {# schemas}}',
    description:
      'Count shown after the composition keyword (oneOf, anyOf or allOf) when an attribute is expanded in the schema builder list. {count} is how many alternative schemas the keyword lists.',
  },
  conditional: {
    id: 'schemaBuilder.canvas.conditional',
    defaultMessage: '<strong>Conditional:</strong> {hasElse, select, true {if/then/else} other {if/then}}',
    description:
      'Line shown when an attribute with a condition is expanded in the schema builder list. {hasElse} is true when the condition also has an else branch, otherwise false. if, then and else are JSON Schema keywords.',
  },
  collapseDetails: {
    id: 'schemaBuilder.canvas.collapseDetails',
    defaultMessage: 'Collapse details',
    description:
      'Screen reader label of the arrow that hides the nested content of an expanded attribute or rule in the schema builder list.',
  },
  expandDetails: {
    id: 'schemaBuilder.canvas.expandDetails',
    defaultMessage: 'Expand details',
    description: 'Screen reader label of the arrow that shows the nested content of an attribute or rule in the schema builder list.',
  },
  remove: {
    id: 'schemaBuilder.canvas.remove',
    defaultMessage: 'Remove {name}',
    description:
      'Screen reader label of the close button that removes an attribute or rule from the schema builder list. {name} is the attribute or rule name, shown as stored.',
  },
  heading: {
    id: 'schemaBuilder.canvas.heading',
    defaultMessage: '{kind, select, rule {Rules ({count, number})} other {Attributes ({count, number})}}',
    description:
      'Heading of the list in the middle column of the schema builder. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab; {count} is how many the selected class has.',
  },
  noClassSelected: {
    id: 'schemaBuilder.canvas.noClassSelected',
    defaultMessage: 'No Class Selected',
    description: 'Heading of the middle column of the schema builder when no class is selected.',
  },
  noClassSelectedBody: {
    id: 'schemaBuilder.canvas.noClassSelectedBody',
    defaultMessage:
      '{kind, select, rule {Select or create a class to start defining rules} other {Select or create a class to start defining attributes}}',
    description:
      'Text under the No Class Selected heading in the schema builder. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.',
  },
  editDescription: {
    id: 'schemaBuilder.canvas.editDescription',
    defaultMessage:
      '{kind, select, rule {Click a rule to view and modify its properties. Use the drag handle to reorder, or click the expand arrow to preview nested content.} other {Click an attribute to view and modify its properties. Use the drag handle to reorder, or click the expand arrow to preview nested content.}}',
    description:
      'Description under the heading of the list in the middle column of the schema builder, when it can be edited. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.',
  },
  noneDefined: {
    id: 'schemaBuilder.canvas.noneDefined',
    defaultMessage: '{kind, select, rule {No rules defined yet.} other {No attributes defined yet.}}',
    description:
      'Shown in the middle column of the schema builder when the selected class has nothing in it. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.',
  },
  addFirst: {
    id: 'schemaBuilder.canvas.addFirst',
    defaultMessage: '{kind, select, rule {Add first rule} other {Add first attribute}}',
    description:
      'Button shown in the middle column of the schema builder when the selected class is empty. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.',
  },
  roleDescription: {
    id: 'schemaBuilder.canvas.roleDescription',
    defaultMessage: '{kind, select, rule {sortable rule} other {sortable attribute}}',
    description:
      "What a screen reader calls the drag handle of an attribute or rule in the schema builder list (its role description), said with the handle's label. Lowercase, like a role name. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.",
  },
  dragHandleLabel: {
    id: 'schemaBuilder.canvas.dragHandleLabel',
    defaultMessage:
      '{kind, select, rule {Reorder rule {name}. Press space to pick it up, the arrow keys to move it and space to drop it.} other {Reorder attribute {name}. Press space to pick it up, the arrow keys to move it and space to drop it.}}',
    description:
      'Accessible name, for screen readers, of the drag handle of an attribute or rule in the schema builder list. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab; {name} is the attribute or rule name, shown as stored.',
  },
  dragInstructions: {
    id: 'schemaBuilder.canvas.dragInstructions',
    defaultMessage:
      '{kind, select, rule {To pick up a rule, press the space bar or Enter. While dragging, use the up and down arrow keys to move the rule in the list. Press the space bar or Enter again to drop it in its new position, or press Escape to cancel.} other {To pick up an attribute, press the space bar or Enter. While dragging, use the up and down arrow keys to move the attribute in the list. Press the space bar or Enter again to drop it in its new position, or press Escape to cancel.}}',
    description:
      'Screen reader instructions read when the drag handle of an attribute or rule in the schema builder list receives focus. {kind} is rule on the Policy Schema tab and attribute on the Document Schema tab.',
  },
  dragStart: {
    id: 'schemaBuilder.canvas.dragStart',
    defaultMessage:
      '{kind, select, rule {Picked up rule {name}, position {position} of {total}.} other {Picked up attribute {name}, position {position} of {total}.}}',
    description:
      'Screen reader announcement when an attribute or rule is picked up in the schema builder list. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are its place in the list and the list length, counted from 1.',
  },
  dragOver: {
    id: 'schemaBuilder.canvas.dragOver',
    defaultMessage:
      '{kind, select, rule {Rule {name} is over position {position} of {total}.} other {Attribute {name} is over position {position} of {total}.}}',
    description:
      'Screen reader announcement while an attribute or rule is dragged over a place in the schema builder list. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are the place it is over and the list length, counted from 1.',
  },
  dragOverNowhere: {
    id: 'schemaBuilder.canvas.dragOverNowhere',
    defaultMessage:
      '{kind, select, rule {Rule {name} is not over a place where it can be dropped.} other {Attribute {name} is not over a place where it can be dropped.}}',
    description:
      'Screen reader announcement while an attribute or rule is dragged outside the schema builder list. {kind} is rule or attribute; {name} is its name, shown as stored.',
  },
  dragEndMoved: {
    id: 'schemaBuilder.canvas.dragEndMoved',
    defaultMessage:
      '{kind, select, rule {Dropped rule {name}. It is now at position {position} of {total}.} other {Dropped attribute {name}. It is now at position {position} of {total}.}}',
    description:
      'Screen reader announcement when an attribute or rule is dropped on another place in the schema builder list and moves there. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are its new place and the list length, counted from 1.',
  },
  dragEndSame: {
    id: 'schemaBuilder.canvas.dragEndSame',
    defaultMessage:
      '{kind, select, rule {Dropped rule {name} where it was. It stays at position {position} of {total}.} other {Dropped attribute {name} where it was. It stays at position {position} of {total}.}}',
    description:
      'Screen reader announcement when an attribute or rule is dropped back on its own place in the schema builder list, so nothing moves. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are its place and the list length, counted from 1.',
  },
  dragEndNowhere: {
    id: 'schemaBuilder.canvas.dragEndNowhere',
    defaultMessage:
      '{kind, select, rule {Dropped rule {name} outside the list. It stays at position {position} of {total}.} other {Dropped attribute {name} outside the list. It stays at position {position} of {total}.}}',
    description:
      'Screen reader announcement when an attribute or rule is dropped outside the schema builder list, so nothing moves. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are its place and the list length, counted from 1.',
  },
  dragCancel: {
    id: 'schemaBuilder.canvas.dragCancel',
    defaultMessage:
      '{kind, select, rule {Move cancelled. Rule {name} stays at position {position} of {total}.} other {Move cancelled. Attribute {name} stays at position {position} of {total}.}}',
    description:
      'Screen reader announcement when the move of an attribute or rule in the schema builder list is cancelled with Escape. {kind} is rule or attribute; {name} is its name, shown as stored; {position} and {total} are its place and the list length, counted from 1.',
  },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface SchemaAttribute {
  type?: string;
  description?: string;
  'x-aws-idp-attribute-type'?: string;
  readOnly?: boolean;
  writeOnly?: boolean;
  deprecated?: boolean;
  const?: unknown;
  enum?: unknown[];
  oneOf?: Record<string, unknown>[];
  anyOf?: Record<string, unknown>[];
  allOf?: Record<string, unknown>[];
  if?: Record<string, unknown>;
  else?: Record<string, unknown>;
  properties?: Record<string, SchemaAttribute>;
  items?: SchemaAttribute;
  $ref?: string;
  [key: string]: unknown;
}

interface AvailableClass {
  name: string;
  id: string;
  [key: string]: unknown;
}

interface SortableAttributeItemProps {
  id: string;
  name: string;
  attribute: SchemaAttribute;
  isSelected: boolean;
  isRequired: boolean;
  onSelect: (name: string) => void;
  onRemove: (name: string) => void;
  onNavigateToClass?: ((classId: string) => void) | null;
  onNavigateToAttribute?: ((classId: string, attributeName: string | null) => void) | null;
  availableClasses?: AvailableClass[];
  /** Whether the rule may hold values from one document (Policy Schema only). */
  specificity?: SpecificityFlag;
  /** What the list holds: rules on the Policy Schema tab, attributes otherwise. */
  kind: 'attribute' | 'rule';
}

interface SelectedClass {
  name?: string;
  attributes: {
    properties?: Record<string, SchemaAttribute>;
    required?: string[];
  };
  [key: string]: unknown;
}

interface SchemaCanvasProps {
  selectedClass?: SelectedClass | null;
  selectedAttributeId?: string | null;
  onSelectAttribute: (name: string) => void;
  onUpdateAttribute?: (name: string, updates: Record<string, unknown>) => void;
  onRemoveAttribute: (name: string) => void;
  onReorder: (oldIndex: number, newIndex: number) => void;
  onNavigateToClass?: ((classId: string) => void) | null;
  onNavigateToAttribute?: ((classId: string, attributeName: string | null) => void) | null;
  onAddAttribute?: (() => void) | null;
  availableClasses?: AvailableClass[];
  isRuleSchema?: boolean;
  /** The server's document-specific findings, for the Policy Schema tab. */
  specificityFindings?: PolicyRuleFindings | null;
}

const SortableAttributeItem = ({
  id,
  name,
  attribute,
  isSelected,
  isRequired,
  onSelect,
  onRemove,
  onNavigateToClass,
  onNavigateToAttribute,
  availableClasses,
  specificity = 'none',
  kind,
}: SortableAttributeItemProps) => {
  const intl = useIntl();
  const [isExpanded, setIsExpanded] = useState(false);
  const readOnly = useSchemaBuilderReadOnly();
  const { attributes, listeners, setNodeRef, transform, transition } = useSortable({
    id,
    disabled: readOnly,
    // dnd-kit's own role description is the English 'sortable'.
    attributes: { roleDescription: intl.formatMessage(messages.roleDescription, { kind }) },
  });

  const style = {
    transform: CSS.Transform.toString(transform),
    transition,
  };

  const hasNestedProperties = attribute.type === 'object' && attribute.properties && Object.keys(attribute.properties).length > 0;
  const hasComposition = attribute.oneOf || attribute.anyOf || attribute.allOf;
  const hasConditional = attribute.if;
  // Remove array items from expandable - arrays now only show badges
  const isExpandable = hasNestedProperties || hasComposition || hasConditional;

  const handleBadgeClick = (e: React.MouseEvent | React.KeyboardEvent, className: string) => {
    e.stopPropagation();
    if (availableClasses) {
      const referencedClass = availableClasses.find((cls) => cls.name === className);
      if (referencedClass) {
        if (onNavigateToAttribute) {
          onNavigateToAttribute(referencedClass.id, null);
        } else if (onNavigateToClass) {
          onNavigateToClass(referencedClass.id);
        }
      }
    }
  };

  // Individual badge getter functions - each returns a single badge or null
  const getTypeBadge = (): React.JSX.Element | null => {
    const badgeInfo = getTypeBadgeText(attribute, intl);
    if (!badgeInfo) return null;

    // If there's a referenced class, make it clickable
    if (badgeInfo.className) {
      return (
        <span
          onClick={(e) => handleBadgeClick(e, badgeInfo.className as string)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              handleBadgeClick(e, badgeInfo.className as string);
            }
          }}
          role="button"
          tabIndex={0}
          style={{ cursor: 'pointer' }}
        >
          <Badge color={badgeInfo.color as 'blue' | 'green' | 'grey' | 'red'}>{badgeInfo.text}</Badge>
        </span>
      );
    }

    // Otherwise just return the badge
    return <Badge color={badgeInfo.color as 'blue' | 'green' | 'grey' | 'red'}>{badgeInfo.text}</Badge>;
  };

  const getRequiredBadge = (): React.JSX.Element | null => {
    if (!isRequired) return null;
    return <Badge color="red">{intl.formatMessage(messages.badgeRequired)}</Badge>;
  };

  const getReadOnlyBadge = (): React.JSX.Element | null => {
    if (!attribute.readOnly) return null;
    return <Badge>{intl.formatMessage(messages.badgeReadOnly)}</Badge>;
  };

  const getWriteOnlyBadge = (): React.JSX.Element | null => {
    if (!attribute.writeOnly) return null;
    return <Badge>{intl.formatMessage(messages.badgeWriteOnly)}</Badge>;
  };

  const getDeprecatedBadge = (): React.JSX.Element | null => {
    if (!attribute.deprecated) return null;
    return <Badge>{intl.formatMessage(messages.badgeDeprecated)}</Badge>;
  };

  const getConstBadge = (): React.JSX.Element | null => {
    // Check both attribute level and items level (for simple arrays)
    const hasConst = attribute.const !== undefined || (attribute.type === 'array' && attribute.items?.const !== undefined);
    if (!hasConst) return null;
    return <Badge color="blue">{intl.formatMessage(messages.badgeConst)}</Badge>;
  };

  const getEnumBadge = (): React.JSX.Element | null => {
    // Check both attribute level and items level (for simple arrays)
    const hasEnum = attribute.enum || (attribute.type === 'array' && attribute.items?.enum);
    if (!hasEnum) return null;
    return <Badge color="blue">{intl.formatMessage(messages.badgeEnum)}</Badge>;
  };

  const getCompositionBadge = (): React.JSX.Element | null => {
    if (!hasComposition) return null;
    let compositionType = 'allOf';
    if (attribute.oneOf) {
      compositionType = 'oneOf';
    } else if (attribute.anyOf) {
      compositionType = 'anyOf';
    }
    return <Badge color="blue">{compositionType}</Badge>;
  };

  const getSpecificityBadge = (): React.JSX.Element | null => {
    if (specificity !== 'flagged') return null;
    return (
      <StatusIndicator type="warning">
        <FormattedMessage {...specificityMessages.badge} />
      </StatusIndicator>
    );
  };

  const getConditionalBadge = (): React.JSX.Element | null => {
    if (!hasConditional) return null;
    return <Badge color="blue">{intl.formatMessage(messages.badgeIfThen)}</Badge>;
  };

  const renderNestedContent = (): React.JSX.Element | null => {
    if (hasNestedProperties) {
      return (
        <Box padding={{ left: 'l' }}>
          <SpaceBetween size="xs">
            {Object.entries(attribute.properties as Record<string, SchemaAttribute>).map(([propName, propValue]) => (
              <Box
                key={propName}
                padding="xs"
                {...({ style: { borderLeft: `2px solid ${colorBorderDividerDefault}` } } as Record<string, unknown>)}
              >
                <div style={{ fontSize: '12px' }}>
                  <strong>{propName}</strong>:{' '}
                  <Badge color={getTypeColor(propValue.type) as 'blue' | 'green' | 'grey' | 'red'}>{propValue.type}</Badge>
                  {propValue.description && <div style={{ color: colorTextBodySecondary, marginTop: '2px' }}>{propValue.description}</div>}
                </div>
              </Box>
            ))}
          </SpaceBetween>
        </Box>
      );
    }

    if (hasComposition) {
      let compositionKey: 'allOf' | 'oneOf' | 'anyOf' = 'allOf';
      if (attribute.oneOf) {
        compositionKey = 'oneOf';
      } else if (attribute.anyOf) {
        compositionKey = 'anyOf';
      }
      const schemas = attribute[compositionKey] as Record<string, unknown>[];
      return (
        <Box padding={{ left: 'l' }}>
          <div style={{ fontSize: '12px', borderLeft: `2px solid ${colorBorderDividerDefault}`, paddingLeft: '8px' }}>
            <strong>{compositionKey}:</strong> <FormattedMessage {...messages.schemaCount} values={{ count: schemas.length }} />
          </div>
        </Box>
      );
    }

    if (hasConditional) {
      return (
        <Box padding={{ left: 'l' }}>
          <div style={{ fontSize: '12px', borderLeft: `2px solid ${colorBorderDividerDefault}`, paddingLeft: '8px' }}>
            <FormattedMessage {...messages.conditional} values={{ hasElse: String(Boolean(attribute.else)), strong: bold }} />
          </div>
        </Box>
      );
    }

    return null;
  };

  return (
    <div
      ref={setNodeRef}
      style={{
        ...style,
        marginBottom: '12px',
      }}
    >
      <Container disableContentPaddings={false}>
        <div
          onClick={() => onSelect(name)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              onSelect(name);
            }
          }}
          role="button"
          tabIndex={0}
          style={{
            cursor: 'pointer',
            padding: '12px',
            borderRadius: '8px',
            border: isSelected ? `2px solid ${colorBorderItemSelected}` : '2px solid transparent',
            backgroundColor: isSelected ? colorBackgroundItemSelected : 'transparent',
            transition: 'all 0.2s ease',
          }}
        >
          <SpaceBetween size="xs">
            <Box>
              <SpaceBetween direction="horizontal" size="s" alignItems="center">
                {!readOnly && (
                  <span
                    style={{ cursor: 'grab', display: 'flex', alignItems: 'center' }}
                    {...attributes}
                    {...listeners}
                    aria-label={intl.formatMessage(messages.dragHandleLabel, { kind, name })}
                  >
                    <Icon name="drag-indicator" />
                  </span>
                )}
                {isExpandable && (
                  <span
                    style={{ cursor: 'pointer', display: 'flex', alignItems: 'center' }}
                    onClick={(e) => {
                      e.stopPropagation();
                      setIsExpanded(!isExpanded);
                    }}
                    role="button"
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.stopPropagation();
                        setIsExpanded(!isExpanded);
                      }
                    }}
                    aria-label={intl.formatMessage(isExpanded ? messages.collapseDetails : messages.expandDetails)}
                  >
                    <Icon name={isExpanded ? 'caret-down-filled' : 'caret-right-filled'} />
                  </span>
                )}
                <Box fontWeight="bold">{name}</Box>
                <div style={{ display: 'flex', gap: '6px', flexWrap: 'wrap', alignItems: 'center' }}>
                  {[
                    { key: 'type', component: getTypeBadge() },
                    { key: 'required', component: getRequiredBadge() },
                    { key: 'readonly', component: getReadOnlyBadge() },
                    { key: 'writeonly', component: getWriteOnlyBadge() },
                    { key: 'deprecated', component: getDeprecatedBadge() },
                    { key: 'const', component: getConstBadge() },
                    { key: 'enum', component: getEnumBadge() },
                    { key: 'composition', component: getCompositionBadge() },
                    { key: 'conditional', component: getConditionalBadge() },
                    { key: 'specificity', component: getSpecificityBadge() },
                  ]
                    .filter((item) => item.component)
                    .map((item) => (
                      <React.Fragment key={item.key}>{item.component}</React.Fragment>
                    ))}
                </div>
                {!readOnly && (
                  <Box float="right">
                    <Button
                      variant="icon"
                      iconName="close"
                      onClick={(e) => {
                        e.stopPropagation();
                        onRemove(name);
                      }}
                      ariaLabel={intl.formatMessage(messages.remove, { name })}
                    />
                  </Box>
                )}
              </SpaceBetween>
            </Box>
            {attribute.description && (
              <Box fontSize="body-s" color="text-body-secondary">
                {attribute.description}
              </Box>
            )}
            {isExpanded && isExpandable && renderNestedContent()}
          </SpaceBetween>
        </div>
      </Container>
    </div>
  );
};

// Memoize SortableAttributeItem to prevent re-renders of unselected items
const MemoizedSortableAttributeItem = React.memo(SortableAttributeItem);

/**
 * The screen reader text of the drag and drop of the attribute (or rule) list: `names` is the list in
 * its current order, and a drop only moves an item when it ends over another item, so each sentence says
 * what that drop does. An item is named by its attribute or rule name and its place, never by an internal id.
 */
export const buildCanvasAccessibility = (
  intl: IntlShape,
  kind: 'attribute' | 'rule',
  names: readonly string[],
): { announcements: Announcements; screenReaderInstructions: ScreenReaderInstructions } => {
  const place = (id: string | number | undefined): { name: string; position: number; total: number } => {
    const name = String(id);
    return { name, position: names.indexOf(name) + 1, total: names.length };
  };
  const announcements: Announcements = {
    onDragStart: ({ active }) => intl.formatMessage(messages.dragStart, { kind, ...place(active.id) }),
    onDragOver: ({ active, over }) =>
      over
        ? intl.formatMessage(messages.dragOver, { kind, name: String(active.id), position: place(over.id).position, total: names.length })
        : intl.formatMessage(messages.dragOverNowhere, { kind, name: String(active.id) }),
    onDragEnd: ({ active, over }) => {
      if (!over) return intl.formatMessage(messages.dragEndNowhere, { kind, ...place(active.id) });
      if (over.id === active.id) return intl.formatMessage(messages.dragEndSame, { kind, ...place(active.id) });
      return intl.formatMessage(messages.dragEndMoved, {
        kind,
        name: String(active.id),
        position: place(over.id).position,
        total: names.length,
      });
    },
    onDragCancel: ({ active }) => intl.formatMessage(messages.dragCancel, { kind, ...place(active.id) }),
  };
  const screenReaderInstructions: ScreenReaderInstructions = { draggable: intl.formatMessage(messages.dragInstructions, { kind }) };
  return { announcements, screenReaderInstructions };
};

const SchemaCanvas = ({
  selectedClass = null,
  selectedAttributeId = null,
  onSelectAttribute,
  onRemoveAttribute,
  onReorder,
  onNavigateToClass = null,
  onNavigateToAttribute = null,
  onAddAttribute = null,
  availableClasses = [],
  isRuleSchema = false,
  specificityFindings = null,
}: SchemaCanvasProps) => {
  const intl = useIntl();
  const readOnly = useSchemaBuilderReadOnly();
  const sensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    }),
  );

  const kind = isRuleSchema ? 'rule' : 'attribute';
  const attributeNames = Object.keys(selectedClass?.attributes.properties || {});
  const namesKey = attributeNames.join('\u0000');

  const accessibility = useMemo(
    () => buildCanvasAccessibility(intl, kind, namesKey === '' ? [] : namesKey.split('\u0000')),
    [intl, kind, namesKey],
  );

  if (!selectedClass) {
    return (
      <Box textAlign="center" padding="xxl">
        <Header variant="h3">{intl.formatMessage(messages.noClassSelected)}</Header>
        <p>{intl.formatMessage(messages.noClassSelectedBody, { kind })}</p>
      </Box>
    );
  }

  const attributes = Object.entries(selectedClass.attributes.properties || {});
  const attributeIds = attributes.map(([attributeName]) => attributeName);
  const requiredAttributes = selectedClass.attributes.required || [];

  const handleDragEnd = (event: DragEndEvent) => {
    if (readOnly) return;
    const { active, over } = event;

    if (!over || !active) return;

    if (active.id !== over.id) {
      const oldIndex = attributeIds.indexOf(active.id as string);
      const newIndex = attributeIds.indexOf(over.id as string);
      onReorder(oldIndex, newIndex);
    }
  };

  return (
    <Box>
      <Header
        variant="h3"
        description={
          readOnly
            ? intl.formatMessage(isRuleSchema ? messages.readOnlyRules : messages.readOnlyAttributes)
            : intl.formatMessage(messages.editDescription, { kind })
        }
      >
        {intl.formatMessage(messages.heading, { kind, count: attributes.length })}
      </Header>
      <SpaceBetween size="s">
        {attributes.length === 0 ? (
          <Box textAlign="center" padding="l" color="text-body-secondary">
            <SpaceBetween size="s" alignItems="center">
              <span>{intl.formatMessage(messages.noneDefined, { kind })}</span>
              {onAddAttribute && (
                <Button iconName="add-plus" onClick={onAddAttribute}>
                  {intl.formatMessage(messages.addFirst, { kind })}
                </Button>
              )}
            </SpaceBetween>
          </Box>
        ) : (
          <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={handleDragEnd} accessibility={accessibility}>
            <SortableContext items={attributeIds} strategy={verticalListSortingStrategy}>
              {attributes.map(([attributeName, attribute]) => (
                <MemoizedSortableAttributeItem
                  key={attributeName}
                  id={attributeName}
                  name={attributeName}
                  attribute={attribute}
                  isSelected={selectedAttributeId === attributeName}
                  isRequired={requiredAttributes.includes(attributeName)}
                  onSelect={onSelectAttribute}
                  onRemove={onRemoveAttribute}
                  onNavigateToClass={onNavigateToClass}
                  onNavigateToAttribute={onNavigateToAttribute}
                  availableClasses={availableClasses}
                  kind={kind}
                  specificity={
                    isRuleSchema
                      ? specificityFlag(
                          findingFor(specificityFindings, selectedClass.name, attributeName),
                          attributeName,
                          attribute.description,
                          (attribute as Record<string, unknown>)[X_AWS_IDP_SPECIFICITY_REVIEWED],
                        )
                      : 'none'
                  }
                />
              ))}
            </SortableContext>
          </DndContext>
        )}
      </SpaceBetween>
    </Box>
  );
};

// Memoize the component to prevent re-renders when props haven't changed
export default React.memo(SchemaCanvas);
