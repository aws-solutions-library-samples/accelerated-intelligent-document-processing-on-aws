import React from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Header, FormField, Input } from '@cloudscape-design/components';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
  multipleOf?: number;
  [key: string]: unknown;
}

interface NumberConstraintsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
}

const messages = defineMessages<{
  header: NoMessageValues;
  minimumLabel: NoMessageValues;
  minimumDescription: NoMessageValues;
  exclusiveMinimumLabel: NoMessageValues;
  exclusiveMinimumDescription: NoMessageValues;
  maximumLabel: NoMessageValues;
  maximumDescription: NoMessageValues;
  exclusiveMaximumLabel: NoMessageValues;
  exclusiveMaximumDescription: NoMessageValues;
  multipleOfLabel: NoMessageValues;
  multipleOfDescription: NoMessageValues;
  multipleOfPlaceholder: NoMessageValues;
}>({
  header: {
    id: 'schemaBuilder.constraints.number.header',
    defaultMessage: 'Number Constraints',
    description:
      'Heading of the group of constraint fields shown in the attribute inspector of the schema builder for a number or integer attribute.',
  },
  minimumLabel: {
    id: 'schemaBuilder.constraints.number.minimumLabel',
    defaultMessage: 'Minimum',
    description:
      'Label of the field for the smallest allowed value of a number attribute (the JSON Schema minimum keyword) in the schema builder.',
  },
  minimumDescription: {
    id: 'schemaBuilder.constraints.number.minimumDescription',
    defaultMessage: 'Minimum value (inclusive)',
    description: 'Help under the Minimum field of a number attribute in the schema builder. Inclusive means the value itself is allowed.',
  },
  exclusiveMinimumLabel: {
    id: 'schemaBuilder.constraints.number.exclusiveMinimumLabel',
    defaultMessage: 'Exclusive Minimum',
    description:
      'Label of the field for the lower bound a number must exceed (the JSON Schema exclusiveMinimum keyword) in the schema builder.',
  },
  exclusiveMinimumDescription: {
    id: 'schemaBuilder.constraints.number.exclusiveMinimumDescription',
    defaultMessage: 'Minimum value (exclusive, value must be greater than this)',
    description: 'Help under the Exclusive Minimum field of a number attribute in the schema builder.',
  },
  maximumLabel: {
    id: 'schemaBuilder.constraints.number.maximumLabel',
    defaultMessage: 'Maximum',
    description:
      'Label of the field for the largest allowed value of a number attribute (the JSON Schema maximum keyword) in the schema builder.',
  },
  maximumDescription: {
    id: 'schemaBuilder.constraints.number.maximumDescription',
    defaultMessage: 'Maximum value (inclusive)',
    description: 'Help under the Maximum field of a number attribute in the schema builder. Inclusive means the value itself is allowed.',
  },
  exclusiveMaximumLabel: {
    id: 'schemaBuilder.constraints.number.exclusiveMaximumLabel',
    defaultMessage: 'Exclusive Maximum',
    description:
      'Label of the field for the upper bound a number must stay under (the JSON Schema exclusiveMaximum keyword) in the schema builder.',
  },
  exclusiveMaximumDescription: {
    id: 'schemaBuilder.constraints.number.exclusiveMaximumDescription',
    defaultMessage: 'Maximum value (exclusive, value must be less than this)',
    description: 'Help under the Exclusive Maximum field of a number attribute in the schema builder.',
  },
  multipleOfLabel: {
    id: 'schemaBuilder.constraints.number.multipleOfLabel',
    defaultMessage: 'Multiple Of',
    description:
      'Label of the field for the number a value must be a multiple of (the JSON Schema multipleOf keyword) in the schema builder.',
  },
  multipleOfDescription: {
    id: 'schemaBuilder.constraints.number.multipleOfDescription',
    defaultMessage: 'Value must be a multiple of this number',
    description: 'Help under the Multiple Of field of a number attribute in the schema builder.',
  },
  multipleOfPlaceholder: {
    id: 'schemaBuilder.constraints.number.multipleOfPlaceholder',
    defaultMessage: 'e.g., 0.01 for currency, 5 for intervals',
    description: 'Example shown in the empty Multiple Of field of a number attribute in the schema builder. The numbers are examples.',
  },
});

const NumberConstraints = ({ attribute, onUpdate }: NumberConstraintsProps): React.JSX.Element | null => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  if (attribute.type !== 'number' && attribute.type !== 'integer') return null;

  return (
    <>
      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.header)}</Header>

      <FormField label={intl.formatMessage(messages.minimumLabel)} description={intl.formatMessage(messages.minimumDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          step="any"
          value={attribute.minimum?.toString() || ''}
          onChange={({ detail }) => {
            const updates: Partial<SchemaAttribute> = { minimum: detail.value ? parseFloat(detail.value) : undefined };
            if (detail.value && attribute.exclusiveMinimum !== undefined) {
              updates.exclusiveMinimum = undefined;
            }
            onUpdate(updates);
          }}
          disabled={attribute.exclusiveMinimum !== undefined}
        />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.exclusiveMinimumLabel)}
        description={intl.formatMessage(messages.exclusiveMinimumDescription)}
      >
        <Input
          readOnly={readOnly}
          type="number"
          step="any"
          value={attribute.exclusiveMinimum?.toString() || ''}
          onChange={({ detail }) => {
            const updates: Partial<SchemaAttribute> = { exclusiveMinimum: detail.value ? parseFloat(detail.value) : undefined };
            if (detail.value && attribute.minimum !== undefined) {
              updates.minimum = undefined;
            }
            onUpdate(updates);
          }}
          disabled={attribute.minimum !== undefined}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.maximumLabel)} description={intl.formatMessage(messages.maximumDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          step="any"
          value={attribute.maximum?.toString() || ''}
          onChange={({ detail }) => {
            const updates: Partial<SchemaAttribute> = { maximum: detail.value ? parseFloat(detail.value) : undefined };
            if (detail.value && attribute.exclusiveMaximum !== undefined) {
              updates.exclusiveMaximum = undefined;
            }
            onUpdate(updates);
          }}
          disabled={attribute.exclusiveMaximum !== undefined}
        />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.exclusiveMaximumLabel)}
        description={intl.formatMessage(messages.exclusiveMaximumDescription)}
      >
        <Input
          readOnly={readOnly}
          type="number"
          step="any"
          value={attribute.exclusiveMaximum?.toString() || ''}
          onChange={({ detail }) => {
            const updates: Partial<SchemaAttribute> = { exclusiveMaximum: detail.value ? parseFloat(detail.value) : undefined };
            if (detail.value && attribute.maximum !== undefined) {
              updates.maximum = undefined;
            }
            onUpdate(updates);
          }}
          disabled={attribute.maximum !== undefined}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.multipleOfLabel)} description={intl.formatMessage(messages.multipleOfDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          step="any"
          value={attribute.multipleOf?.toString() || ''}
          onChange={({ detail }) => onUpdate({ multipleOf: detail.value ? parseFloat(detail.value) : undefined })}
          placeholder={intl.formatMessage(messages.multipleOfPlaceholder)}
        />
      </FormField>
    </>
  );
};

export default NumberConstraints;
