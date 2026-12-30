import React, { useState, useEffect } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Header, FormField, Input, TokenGroup, Button, SpaceBetween } from '@cloudscape-design/components';
import { ClassLike, formatValueForInput, parseInputValue, resolveAttributeType } from '../utils/schemaHelpers';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  const?: unknown;
  enum?: unknown[];
  items?: {
    type?: string;
    $ref?: string;
    const?: unknown;
    enum?: unknown[];
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

interface ValueConstraintsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
  /** Used only to resolve a `$ref`'d attribute's real type when parsing Const. */
  availableClasses?: ClassLike[];
}

const messages = defineMessages<{
  header: NoMessageValues;
  constLabel: NoMessageValues;
  constDescriptionArray: NoMessageValues;
  constDescriptionField: NoMessageValues;
  constConstraint: { readonly example: string };
  constPlaceholderNumber: NoMessageValues;
  constPlaceholderBoolean: NoMessageValues;
  constPlaceholderDefault: NoMessageValues;
  enumLabel: NoMessageValues;
  enumDescriptionArray: NoMessageValues;
  enumDescriptionField: NoMessageValues;
  enumConstraint: { readonly example: string };
  enumPlaceholderNumber: NoMessageValues;
  enumPlaceholderBoolean: NoMessageValues;
  enumPlaceholderDefault: NoMessageValues;
  removeValue: { readonly value: string };
  clearAll: NoMessageValues;
}>({
  header: {
    id: 'schemaBuilder.constraints.value.header',
    defaultMessage: 'Value Constraints (JSON Schema)',
    description:
      'Heading of the group of value constraint fields (const and enum) shown in the attribute inspector of the schema builder. JSON Schema is the name of the standard.',
  },
  constLabel: {
    id: 'schemaBuilder.constraints.value.constLabel',
    defaultMessage: 'Const (Single Constant Value)',
    description: 'Label of the field holding the one value an attribute must have (the JSON Schema const keyword) in the schema builder.',
  },
  constDescriptionArray: {
    id: 'schemaBuilder.constraints.value.constDescriptionArray',
    defaultMessage: 'Each item in the array must be exactly this value (JSON Schema const).',
    description:
      'Help under the Const field of a list attribute with simple items in the schema builder. const is the JSON Schema keyword.',
  },
  constDescriptionField: {
    id: 'schemaBuilder.constraints.value.constDescriptionField',
    defaultMessage: 'Field must be exactly this value (JSON Schema const).',
    description: 'Help under the Const field of an attribute in the schema builder. const is the JSON Schema keyword.',
  },
  constConstraint: {
    id: 'schemaBuilder.constraints.value.constConstraint',
    defaultMessage: 'Example: {example}',
    description:
      'Hint under the Const field of an attribute in the schema builder. {example} is a sample value written as an example, such as "e.g., 42".',
  },
  constPlaceholderNumber: {
    id: 'schemaBuilder.constraints.value.constPlaceholderNumber',
    defaultMessage: 'e.g., 42',
    description: 'Example shown in the empty Const field of a number attribute in the schema builder. The number is an example.',
  },
  constPlaceholderBoolean: {
    id: 'schemaBuilder.constraints.value.constPlaceholderBoolean',
    defaultMessage: 'e.g., true',
    description:
      'Example shown in the empty Const field of a boolean attribute in the schema builder. true is the JSON value and stays as it is.',
  },
  constPlaceholderDefault: {
    id: 'schemaBuilder.constraints.value.constPlaceholderDefault',
    defaultMessage: 'e.g., active',
    description: 'Example shown in the empty Const field of a text attribute in the schema builder. "active" is a sample value.',
  },
  enumLabel: {
    id: 'schemaBuilder.constraints.value.enumLabel',
    defaultMessage: 'Enum (Allowed Values)',
    description: 'Label of the field holding the values an attribute may take (the JSON Schema enum keyword) in the schema builder.',
  },
  enumDescriptionArray: {
    id: 'schemaBuilder.constraints.value.enumDescriptionArray',
    defaultMessage: 'Allowed values for each item in the array (JSON Schema enum). Comma-separated list.',
    description: 'Help under the Enum field of a list attribute with simple items in the schema builder. enum is the JSON Schema keyword.',
  },
  enumDescriptionField: {
    id: 'schemaBuilder.constraints.value.enumDescriptionField',
    defaultMessage: 'Allowed values for this field (JSON Schema enum). Comma-separated list.',
    description: 'Help under the Enum field of an attribute in the schema builder. enum is the JSON Schema keyword.',
  },
  enumConstraint: {
    id: 'schemaBuilder.constraints.value.enumConstraint',
    defaultMessage: 'Example: {example} - Values are comma-separated',
    description:
      'Hint under the Enum field of an attribute in the schema builder. {example} is a sample list of values written as an example, such as "e.g., 1, 2, 3".',
  },
  enumPlaceholderNumber: {
    id: 'schemaBuilder.constraints.value.enumPlaceholderNumber',
    defaultMessage: 'e.g., 1, 2, 3',
    description: 'Example shown in the empty Enum field of a number attribute in the schema builder. The numbers are examples.',
  },
  enumPlaceholderBoolean: {
    id: 'schemaBuilder.constraints.value.enumPlaceholderBoolean',
    defaultMessage: 'e.g., true, false',
    description:
      'Example shown in the empty Enum field of a boolean attribute in the schema builder. true and false are the JSON values and stay as they are.',
  },
  enumPlaceholderDefault: {
    id: 'schemaBuilder.constraints.value.enumPlaceholderDefault',
    defaultMessage: 'e.g., active, pending, completed',
    description: 'Example shown in the empty Enum field of a text attribute in the schema builder. The words are sample values.',
  },
  removeValue: {
    id: 'schemaBuilder.constraints.value.removeValue',
    defaultMessage: 'Remove {value}',
    description:
      'Accessible label of the dismiss button of one value token of the Enum field in the schema builder. {value} is the value, shown as stored.',
  },
  clearAll: {
    id: 'schemaBuilder.constraints.value.clearAll',
    defaultMessage: 'Clear all enum values',
    description: 'Button under the value tokens of the Enum field of an attribute that removes every value in the schema builder.',
  },
});

const ValueConstraints = ({ attribute, onUpdate, availableClasses }: ValueConstraintsProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  // Local state for buffering user input without immediate parsing
  const [constInput, setConstInput] = useState('');
  const [enumInput, setEnumInput] = useState('');

  // A property written as a bare `{"$ref": "#/$defs/Address"}` has no `type` of
  // its own, so reading `.type` here yields undefined and `parseInputValue` below
  // stored a JSON Const as a raw string. This panel is rendered for EVERY
  // non-rule attribute and its Const/Enum inputs are not gated by type, unlike
  // every sibling constraints panel, so the ref has to be resolved (GitHub #906).
  const resolvedType = resolveAttributeType(attribute, availableClasses);

  // For arrays with simple item types (not $ref), enum/const should be on items, not the array itself
  const isSimpleArray = resolvedType === 'array' && attribute.items && !attribute.items.$ref;
  const effectiveType = isSimpleArray ? attribute.items?.type : resolvedType;

  // Get enum value from the correct location (items for simple arrays, attribute otherwise)
  const currentEnum = isSimpleArray ? attribute.items?.enum : attribute.enum;
  const currentConst = isSimpleArray ? attribute.items?.const : attribute.const;

  // Initialize local state from attribute values
  useEffect(() => {
    setConstInput(formatValueForInput(currentConst));
  }, [currentConst]);

  // Initialize enum input as empty (it's only shown when no enum exists yet)
  useEffect(() => {
    if (!currentEnum || currentEnum.length === 0) {
      setEnumInput('');
    }
  }, [currentEnum]);

  // Helper to update enum/const at the correct level (items for simple arrays)
  const updateValueConstraint = (updates: Record<string, unknown>): void => {
    if (isSimpleArray) {
      // Place enum/const inside items for simple arrays
      // Need to handle undefined values by explicitly removing keys
      const newItems = { ...attribute.items } as Record<string, unknown>;
      Object.keys(updates).forEach((key) => {
        if (updates[key] === undefined) {
          delete newItems[key];
        } else {
          newItems[key] = updates[key];
        }
      });
      onUpdate({ items: newItems as SchemaAttribute['items'] });
    } else {
      onUpdate(updates);
    }
  };

  // Handle Const field blur - parse and update parent state
  const handleConstBlur = (): void => {
    if (!constInput) {
      updateValueConstraint({ const: undefined });
      return;
    }
    const parsed = parseInputValue(constInput, effectiveType);
    updateValueConstraint({ const: parsed });
  };

  // Handle Enum field blur - parse and update parent state
  const handleEnumBlur = (): void => {
    const value = enumInput.trim();
    if (value) {
      try {
        const parsed = JSON.parse(`[${value}]`) as unknown[];
        updateValueConstraint({ enum: parsed });
      } catch {
        const enumValues = value
          .split(',')
          .map((v) => v.trim())
          .filter((v) => v);
        updateValueConstraint({ enum: enumValues.length > 0 ? enumValues : undefined });
      }
      // Clear the input after successful processing
      setEnumInput('');
    }
  };

  // Get placeholder examples based on effective type
  const getEnumPlaceholder = (): string => {
    switch (effectiveType) {
      case 'number':
      case 'integer':
        return intl.formatMessage(messages.enumPlaceholderNumber);
      case 'boolean':
        return intl.formatMessage(messages.enumPlaceholderBoolean);
      default:
        return intl.formatMessage(messages.enumPlaceholderDefault);
    }
  };

  const getConstPlaceholder = (): string => {
    switch (effectiveType) {
      case 'number':
      case 'integer':
        return intl.formatMessage(messages.constPlaceholderNumber);
      case 'boolean':
        return intl.formatMessage(messages.constPlaceholderBoolean);
      default:
        return intl.formatMessage(messages.constPlaceholderDefault);
    }
  };

  // Build description with JSON Schema context
  const enumDescription = intl.formatMessage(isSimpleArray ? messages.enumDescriptionArray : messages.enumDescriptionField);

  const constDescription = intl.formatMessage(isSimpleArray ? messages.constDescriptionArray : messages.constDescriptionField);

  return (
    <>
      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.header)}</Header>

      <FormField
        label={intl.formatMessage(messages.constLabel)}
        description={constDescription}
        constraintText={intl.formatMessage(messages.constConstraint, { example: getConstPlaceholder() })}
      >
        <Input
          readOnly={readOnly}
          value={constInput}
          onChange={({ detail }) => setConstInput(detail.value)}
          onBlur={handleConstBlur}
          placeholder={getConstPlaceholder()}
          disabled={!!currentEnum && currentEnum.length > 0}
        />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.enumLabel)}
        description={enumDescription}
        constraintText={intl.formatMessage(messages.enumConstraint, { example: getEnumPlaceholder() })}
      >
        {currentEnum && currentEnum.length > 0 ? (
          <SpaceBetween size="xs">
            <TokenGroup
              readOnly={readOnly}
              items={currentEnum.map((val) => ({
                label: typeof val === 'object' ? JSON.stringify(val) : String(val),
                dismissLabel: intl.formatMessage(messages.removeValue, { value: `${val}` }),
              }))}
              onDismiss={({ detail: { itemIndex } }) => {
                const newEnum = [...(currentEnum || [])];
                newEnum.splice(itemIndex, 1);
                updateValueConstraint({ enum: newEnum.length > 0 ? newEnum : undefined });
              }}
            />
            {!readOnly && (
              <Button
                variant="link"
                onClick={() => {
                  updateValueConstraint({ enum: undefined });
                }}
              >
                {intl.formatMessage(messages.clearAll)}
              </Button>
            )}
          </SpaceBetween>
        ) : (
          <Input
            readOnly={readOnly}
            placeholder={getEnumPlaceholder()}
            value={enumInput}
            onChange={({ detail }) => setEnumInput(detail.value)}
            onBlur={handleEnumBlur}
            disabled={currentConst !== undefined}
          />
        )}
      </FormField>
    </>
  );
};

export default ValueConstraints;
