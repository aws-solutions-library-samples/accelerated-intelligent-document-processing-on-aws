import React, { useState, useEffect } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { FormField, Textarea, Input } from '@cloudscape-design/components';
import { ClassLike, formatValueForInput, parseInputValue, resolveAttributeType } from '../utils/schemaHelpers';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  description?: string;
  default?: unknown;
  examples?: unknown[];
  [key: string]: unknown;
}

interface MetadataFieldsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
  /** Used only to resolve a `$ref`'d attribute's real type when parsing Default Value. */
  availableClasses?: ClassLike[];
}

const messages = defineMessages<{
  descriptionLabel: NoMessageValues;
  descriptionHelp: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
  examplesLabel: NoMessageValues;
  examplesHelp: NoMessageValues;
  examplesPlaceholder: NoMessageValues;
  defaultLabel: NoMessageValues;
  defaultHelp: NoMessageValues;
  defaultPlaceholder: NoMessageValues;
}>({
  descriptionLabel: {
    id: 'schemaBuilder.constraints.metadata.descriptionLabel',
    defaultMessage: 'Description',
    description: 'Label of the description field of an attribute in the schema builder.',
  },
  descriptionHelp: {
    id: 'schemaBuilder.constraints.metadata.descriptionHelp',
    defaultMessage:
      'Describe what information to extract and provide specific instructions for the LLM. Be clear about format, units, and any special handling needed.',
    description: 'Help under the Description field of an attribute in the schema builder. LLM is an acronym for large language model.',
  },
  descriptionPlaceholder: {
    id: 'schemaBuilder.constraints.metadata.descriptionPlaceholder',
    defaultMessage: 'e.g., The total amount due including tax, formatted as a decimal number',
    description: 'Example shown in the empty Description field of an attribute in the schema builder.',
  },
  examplesLabel: {
    id: 'schemaBuilder.constraints.metadata.examplesLabel',
    defaultMessage: 'Examples',
    description: 'Label of the field holding example values of an attribute (the JSON Schema examples keyword) in the schema builder.',
  },
  examplesHelp: {
    id: 'schemaBuilder.constraints.metadata.examplesHelp',
    defaultMessage:
      'Provide example values to guide extraction. This helps the LLM understand the expected format and content. Enter comma-separated values or a JSON array.',
    description: 'Help under the Examples field of an attribute in the schema builder. LLM is an acronym for large language model.',
  },
  examplesPlaceholder: {
    id: 'schemaBuilder.constraints.metadata.examplesPlaceholder',
    defaultMessage: 'e.g., "INV-2024-001", "PO-12345" or ["John Doe", "Jane Smith"]',
    description:
      'Example shown in the empty Examples field of an attribute in the schema builder. The quoted values and the bracketed JSON array are sample data and stay as they are; "or" joins the two ways of writing them.',
  },
  defaultLabel: {
    id: 'schemaBuilder.constraints.metadata.defaultLabel',
    defaultMessage: 'Default Value',
    description: 'Label of the field holding the fallback value of an attribute (the JSON Schema default keyword) in the schema builder.',
  },
  defaultHelp: {
    id: 'schemaBuilder.constraints.metadata.defaultHelp',
    defaultMessage: 'Fallback value to use if this field is not found or cannot be extracted from the document.',
    description: 'Help under the Default Value field of an attribute in the schema builder.',
  },
  defaultPlaceholder: {
    id: 'schemaBuilder.constraints.metadata.defaultPlaceholder',
    defaultMessage: 'e.g., 0, N/A, or a JSON value',
    description: 'Example shown in the empty Default Value field of an attribute in the schema builder. 0 and N/A are sample values.',
  },
});

const MetadataFields = ({ attribute, onUpdate, availableClasses }: MetadataFieldsProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  // Local state for buffering user input without immediate parsing
  const [examplesInput, setExamplesInput] = useState('');
  const [defaultValueInput, setDefaultValueInput] = useState('');

  // Initialize local state from attribute values
  useEffect(() => {
    if (!attribute.examples) {
      setExamplesInput('');
    } else if (Array.isArray(attribute.examples)) {
      setExamplesInput(attribute.examples.map((ex) => (typeof ex === 'object' ? JSON.stringify(ex) : ex)).join(', '));
    }
  }, [attribute.examples]);

  useEffect(() => {
    setDefaultValueInput(formatValueForInput(attribute.default));
  }, [attribute.default]);

  // Handle Examples field blur - parse and update parent state
  const handleExamplesBlur = (): void => {
    if (!examplesInput.trim()) {
      const updates = { ...attribute };
      delete updates.examples;
      onUpdate(updates);
      return;
    }
    try {
      const parsed = JSON.parse(`[${examplesInput}]`) as unknown[];
      onUpdate({ examples: parsed });
    } catch {
      const examples = examplesInput
        .split(',')
        .map((v) => v.trim())
        .filter((v) => v);
      onUpdate({ examples: examples.length > 0 ? examples : undefined });
    }
  };

  // Handle Default Value field blur - parse and update parent state
  const handleDefaultValueBlur = (): void => {
    if (!defaultValueInput) {
      const updates = { ...attribute };
      delete updates.default;
      onUpdate(updates);
      return;
    }
    // Resolve a bare `$ref` to its target type first: read straight off the node,
    // it is `undefined`, so a JSON default typed into an object field was stored
    // as the raw string rather than parsed (GitHub #906).
    const parsed = parseInputValue(defaultValueInput, resolveAttributeType(attribute, availableClasses));
    onUpdate({ default: parsed });
  };

  return (
    <>
      <FormField label={intl.formatMessage(messages.descriptionLabel)} description={intl.formatMessage(messages.descriptionHelp)}>
        <Textarea
          readOnly={readOnly}
          value={attribute.description || ''}
          onChange={({ detail }) => onUpdate({ description: detail.value || undefined })}
          rows={3}
          placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.examplesLabel)} description={intl.formatMessage(messages.examplesHelp)}>
        <Textarea
          readOnly={readOnly}
          value={examplesInput}
          onChange={({ detail }) => setExamplesInput(detail.value)}
          onBlur={handleExamplesBlur}
          rows={2}
          placeholder={intl.formatMessage(messages.examplesPlaceholder)}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.defaultLabel)} description={intl.formatMessage(messages.defaultHelp)}>
        <Input
          readOnly={readOnly}
          value={defaultValueInput}
          onChange={({ detail }) => setDefaultValueInput(detail.value)}
          onBlur={handleDefaultValueBlur}
          placeholder={intl.formatMessage(messages.defaultPlaceholder)}
        />
      </FormField>
    </>
  );
};

export default MetadataFields;
