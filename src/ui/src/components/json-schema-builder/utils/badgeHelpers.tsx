import React from 'react';
import { Badge } from '@cloudscape-design/components';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { english } from '../../../utils/idpSchemaExtensions';

const messages = defineMessages<{
  documentType: NoMessageValues;
  policyType: NoMessageValues;
  typeAny: NoMessageValues;
  typeArray: NoMessageValues;
  arrayOfObject: NoMessageValues;
  arrayOfClass: { readonly className: string };
  arrayOfType: { readonly type: string };
}>({
  documentType: {
    id: 'schemaBuilder.badge.documentType',
    defaultMessage: 'Document Type',
    description:
      'Badge beside a class name in the Document Schema builder (selection bar and class list) that marks the class as a document type, one the system can recognize.',
  },
  policyType: {
    id: 'schemaBuilder.badge.policyType',
    defaultMessage: 'Policy Type',
    description:
      'Badge beside a class name in the Policy Schema builder (selection bar and class list) that marks the class as a policy type.',
  },
  typeAny: {
    id: 'schemaBuilder.badge.typeAny',
    defaultMessage: 'any',
    description:
      'Type badge of an attribute or rule that declares no type, in the attribute list and the selection bar of the schema builder.',
  },
  typeArray: {
    id: 'schemaBuilder.badge.typeArray',
    defaultMessage: 'array',
    description:
      'Type badge of a list attribute that does not say what its items are, in the attribute list and the selection bar of the schema builder.',
  },
  arrayOfObject: {
    id: 'schemaBuilder.badge.arrayOfObject',
    defaultMessage: 'array[object]',
    description:
      'Type badge of a list attribute whose items are objects defined inline, in the attribute list and the selection bar of the schema builder. The word in brackets is the JSON Schema type object.',
  },
  arrayOfClass: {
    id: 'schemaBuilder.badge.arrayOfClass',
    defaultMessage: 'array[{className}]',
    description:
      'Type badge of a list attribute whose items are of another class, in the attribute list and the selection bar of the schema builder. {className} is the class name, shown as stored.',
  },
  arrayOfType: {
    id: 'schemaBuilder.badge.arrayOfType',
    defaultMessage: 'array[{type}]',
    description:
      'Type badge of a list attribute whose items have a simple type, in the attribute list and the selection bar of the schema builder. {type} is the JSON Schema type of the items, shown as stored (such as string or number).',
  },
});

export const DOCUMENT_TYPE_BADGE_COLOR = 'blue';

interface BadgeInfo {
  text: string;
  color: string;
  className: string | null;
}

interface SchemaAttribute {
  type?: string;
  $ref?: string;
  items?: {
    type?: string;
    $ref?: string;
    properties?: Record<string, unknown>;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export const DocumentTypeBadge = ({ isRuleSchema = false }: { isRuleSchema?: boolean }): React.JSX.Element => {
  const intl = useIntl();
  return <Badge color={DOCUMENT_TYPE_BADGE_COLOR}>{intl.formatMessage(isRuleSchema ? messages.policyType : messages.documentType)}</Badge>;
};

export const getTypeColor = (type: string | undefined): string => {
  switch (type) {
    case 'string':
      return 'blue';
    case 'number':
      return 'green';
    case 'boolean':
      return 'grey';
    case 'object':
      return 'red';
    case 'array':
      return 'blue';
    default:
      return 'grey';
  }
};

export const getTypeBadgeText = (attribute: SchemaAttribute | null | undefined, intl: IntlShape = english()): BadgeInfo | null => {
  if (!attribute) return null;

  // Object with reference: show as "ClassName" (without object prefix)
  // Note: When an attribute has a $ref, it typically doesn't have a type field
  if (attribute.$ref) {
    const className = attribute.$ref.replace('#/$defs/', '');
    return { text: className, color: getTypeColor('object'), className };
  }

  // Array with reference: show as "array[ClassName]"
  if (attribute.type === 'array' && attribute.items?.$ref) {
    const className = attribute.items.$ref.replace('#/$defs/', '');
    return { text: intl.formatMessage(messages.arrayOfClass, { className }), color: getTypeColor('array'), className };
  }

  // Array with simple type: show as "array[type]"
  if (attribute.type === 'array' && attribute.items?.type) {
    return {
      text: intl.formatMessage(messages.arrayOfType, { type: attribute.items.type }),
      color: getTypeColor('array'),
      className: null,
    };
  }

  // Array with inline objects: show as "array[object]"
  if (attribute.type === 'array' && attribute.items?.properties) {
    return { text: intl.formatMessage(messages.arrayOfObject), color: getTypeColor('array'), className: null };
  }

  // Array without items: show generic "array"
  if (attribute.type === 'array') {
    return { text: intl.formatMessage(messages.typeArray), color: getTypeColor('array'), className: null };
  }

  // Simple type or no type
  if (!attribute.type) return { text: intl.formatMessage(messages.typeAny), color: getTypeColor('any'), className: null };
  return { text: attribute.type, color: getTypeColor(attribute.type), className: null };
};

export const formatTypeBadge = (attribute: SchemaAttribute | null | undefined, intl?: IntlShape): React.JSX.Element | null => {
  const badgeInfo = getTypeBadgeText(attribute, intl);
  if (!badgeInfo) return null;
  return <Badge color={badgeInfo.color as 'blue' | 'green' | 'grey' | 'red'}>{badgeInfo.text}</Badge>;
};
