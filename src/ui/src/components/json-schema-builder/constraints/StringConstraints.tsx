import React from 'react';
import { Header, FormField, Input, Select } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { FORMAT_OPTIONS, localizeOptions } from '../../../constants/schemaConstants';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  pattern?: string;
  format?: string;
  minLength?: number;
  maxLength?: number;
  [key: string]: unknown;
}

interface StringConstraintsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
}

const messages = defineMessages<{
  header: NoMessageValues;
  patternLabel: NoMessageValues;
  patternDescription: NoMessageValues;
  patternPlaceholder: NoMessageValues;
  formatLabel: NoMessageValues;
  formatDescription: NoMessageValues;
  formatConstraint: NoMessageValues;
  minLengthLabel: NoMessageValues;
  minLengthDescription: NoMessageValues;
  minLengthPlaceholder: NoMessageValues;
  maxLengthLabel: NoMessageValues;
  maxLengthDescription: NoMessageValues;
  maxLengthPlaceholder: NoMessageValues;
}>({
  header: {
    id: 'schemaBuilder.constraints.string.header',
    defaultMessage: 'String Constraints (JSON Schema)',
    description:
      'Heading of the group of constraint fields shown in the attribute inspector of the schema builder for a string attribute. JSON Schema is the name of the standard.',
  },
  patternLabel: {
    id: 'schemaBuilder.constraints.string.patternLabel',
    defaultMessage: 'Pattern (regex)',
    description:
      'Label of the field holding the regular expression an extracted string must match (the JSON Schema pattern keyword), for a string attribute in the schema builder.',
  },
  patternDescription: {
    id: 'schemaBuilder.constraints.string.patternDescription',
    defaultMessage: 'Regular expression pattern to validate the extracted string format',
    description: 'Help under the Pattern (regex) field of a string attribute in the schema builder.',
  },
  patternPlaceholder: {
    id: 'schemaBuilder.constraints.string.patternPlaceholder',
    defaultMessage: "e.g., ^\\d'{'3'}'-\\d'{'2'}'-\\d'{'4'}'$ for SSN format",
    description:
      'Example shown in the empty Pattern (regex) field of a string attribute in the schema builder. The regular expression ^\\d{3}-\\d{2}-\\d{4}$ is an example to keep as it is; only "e.g.," and the words around it are translated. SSN is the United States social security number.',
  },
  formatLabel: {
    id: 'schemaBuilder.constraints.string.formatLabel',
    defaultMessage: 'Format (JSON Schema)',
    description:
      'Label of the drop-down that picks a JSON Schema built-in string format (the format keyword), for a string attribute in the schema builder.',
  },
  formatDescription: {
    id: 'schemaBuilder.constraints.string.formatDescription',
    defaultMessage: 'JSON Schema built-in format validation. Values must match the specified format exactly.',
    description: 'Help under the Format (JSON Schema) drop-down of a string attribute in the schema builder.',
  },
  formatConstraint: {
    id: 'schemaBuilder.constraints.string.formatConstraint',
    defaultMessage: 'Select a format to enforce validation on extracted values',
    description: 'Hint under the Format (JSON Schema) drop-down of a string attribute in the schema builder.',
  },
  minLengthLabel: {
    id: 'schemaBuilder.constraints.string.minLengthLabel',
    defaultMessage: 'Min Length',
    description:
      'Label of the field for the minimum number of characters of a string attribute (the JSON Schema minLength keyword), in the schema builder.',
  },
  minLengthDescription: {
    id: 'schemaBuilder.constraints.string.minLengthDescription',
    defaultMessage: 'Minimum number of characters required',
    description: 'Help under the Min Length field of a string attribute in the schema builder.',
  },
  minLengthPlaceholder: {
    id: 'schemaBuilder.constraints.string.minLengthPlaceholder',
    defaultMessage: 'e.g., 3',
    description: 'Example shown in the empty Min Length field of a string attribute in the schema builder. The number is an example.',
  },
  maxLengthLabel: {
    id: 'schemaBuilder.constraints.string.maxLengthLabel',
    defaultMessage: 'Max Length',
    description:
      'Label of the field for the maximum number of characters of a string attribute (the JSON Schema maxLength keyword), in the schema builder.',
  },
  maxLengthDescription: {
    id: 'schemaBuilder.constraints.string.maxLengthDescription',
    defaultMessage: 'Maximum number of characters allowed',
    description: 'Help under the Max Length field of a string attribute in the schema builder.',
  },
  maxLengthPlaceholder: {
    id: 'schemaBuilder.constraints.string.maxLengthPlaceholder',
    defaultMessage: 'e.g., 100',
    description: 'Example shown in the empty Max Length field of a string attribute in the schema builder. The number is an example.',
  },
});

const StringConstraints = ({ attribute, onUpdate }: StringConstraintsProps): React.JSX.Element | null => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  if (attribute.type !== 'string') return null;
  const formatOptions = localizeOptions(intl, FORMAT_OPTIONS);

  return (
    <>
      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.header)}</Header>

      <FormField label={intl.formatMessage(messages.patternLabel)} description={intl.formatMessage(messages.patternDescription)}>
        <Input
          readOnly={readOnly}
          value={attribute.pattern || ''}
          onChange={({ detail }) => onUpdate({ pattern: detail.value || undefined })}
          placeholder={intl.formatMessage(messages.patternPlaceholder)}
        />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.formatLabel)}
        description={intl.formatMessage(messages.formatDescription)}
        constraintText={intl.formatMessage(messages.formatConstraint)}
      >
        <Select
          readOnly={readOnly}
          selectedOption={formatOptions.find((opt) => opt.value === (attribute.format || '')) || formatOptions[0]}
          onChange={({ detail }) => onUpdate({ format: detail.selectedOption.value || undefined })}
          options={formatOptions}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.minLengthLabel)} description={intl.formatMessage(messages.minLengthDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.minLength?.toString() || ''}
          onChange={({ detail }) => onUpdate({ minLength: detail.value ? parseInt(detail.value, 10) : undefined })}
          placeholder={intl.formatMessage(messages.minLengthPlaceholder)}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.maxLengthLabel)} description={intl.formatMessage(messages.maxLengthDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.maxLength?.toString() || ''}
          onChange={({ detail }) => onUpdate({ maxLength: detail.value ? parseInt(detail.value, 10) : undefined })}
          placeholder={intl.formatMessage(messages.maxLengthPlaceholder)}
        />
      </FormField>
    </>
  );
};

export default StringConstraints;
