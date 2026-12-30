import React from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Header, FormField, Input, Checkbox } from '@cloudscape-design/components';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  $ref?: string;
  minProperties?: number;
  maxProperties?: number;
  additionalProperties?: boolean | Record<string, unknown>;
  [key: string]: unknown;
}

interface ObjectConstraintsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
}

const messages = defineMessages<{
  header: NoMessageValues;
  minPropertiesLabel: NoMessageValues;
  minPropertiesDescription: NoMessageValues;
  maxPropertiesLabel: NoMessageValues;
  maxPropertiesDescription: NoMessageValues;
  disallowAdditional: NoMessageValues;
}>({
  header: {
    id: 'schemaBuilder.constraints.object.header',
    defaultMessage: 'Object Constraints',
    description:
      'Heading of the group of constraint fields shown in the attribute inspector of the schema builder for an object attribute.',
  },
  minPropertiesLabel: {
    id: 'schemaBuilder.constraints.object.minPropertiesLabel',
    defaultMessage: 'Min Properties',
    description:
      'Label of the field for the minimum number of properties of an object attribute (the JSON Schema minProperties keyword) in the schema builder.',
  },
  minPropertiesDescription: {
    id: 'schemaBuilder.constraints.object.minPropertiesDescription',
    defaultMessage: 'Minimum number of properties',
    description: 'Help under the Min Properties field of an object attribute in the schema builder.',
  },
  maxPropertiesLabel: {
    id: 'schemaBuilder.constraints.object.maxPropertiesLabel',
    defaultMessage: 'Max Properties',
    description:
      'Label of the field for the maximum number of properties of an object attribute (the JSON Schema maxProperties keyword) in the schema builder.',
  },
  maxPropertiesDescription: {
    id: 'schemaBuilder.constraints.object.maxPropertiesDescription',
    defaultMessage: 'Maximum number of properties',
    description: 'Help under the Max Properties field of an object attribute in the schema builder.',
  },
  disallowAdditional: {
    id: 'schemaBuilder.constraints.object.disallowAdditional',
    defaultMessage: 'Disallow Additional Properties',
    description:
      'Text of the checkbox that forbids properties an object attribute does not declare (the JSON Schema additionalProperties keyword) in the schema builder.',
  },
});

const ObjectConstraints = ({ attribute, onUpdate }: ObjectConstraintsProps): React.JSX.Element | null => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  if (attribute.type !== 'object' || attribute.$ref) return null;

  return (
    <>
      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.header)}</Header>

      <FormField
        label={intl.formatMessage(messages.minPropertiesLabel)}
        description={intl.formatMessage(messages.minPropertiesDescription)}
      >
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.minProperties?.toString() || ''}
          onChange={({ detail }) => onUpdate({ minProperties: detail.value ? parseInt(detail.value, 10) : undefined })}
        />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.maxPropertiesLabel)}
        description={intl.formatMessage(messages.maxPropertiesDescription)}
      >
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.maxProperties?.toString() || ''}
          onChange={({ detail }) => onUpdate({ maxProperties: detail.value ? parseInt(detail.value, 10) : undefined })}
        />
      </FormField>

      <Checkbox
        readOnly={readOnly}
        checked={attribute.additionalProperties === false}
        onChange={({ detail }) => onUpdate({ additionalProperties: detail.checked ? false : undefined })}
      >
        {intl.formatMessage(messages.disallowAdditional)}
      </Checkbox>
    </>
  );
};

export default ObjectConstraints;
