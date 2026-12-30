import React from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Header, FormField, Input, Checkbox, ExpandableSection, SpaceBetween } from '@cloudscape-design/components';
import ContainsSchemaBuilder from './ContainsSchemaBuilder';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  minItems?: number;
  maxItems?: number;
  uniqueItems?: boolean;
  contains?: Record<string, unknown>;
  minContains?: number;
  maxContains?: number;
  [key: string]: unknown;
}

interface AvailableClass {
  name: string;
  id?: string;
  description?: string;
}

interface ArrayConstraintsProps {
  attribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
  availableClasses?: AvailableClass[];
}

const messages = defineMessages<{
  header: NoMessageValues;
  minItemsLabel: NoMessageValues;
  minItemsDescription: NoMessageValues;
  minItemsPlaceholder: NoMessageValues;
  maxItemsLabel: NoMessageValues;
  maxItemsDescription: NoMessageValues;
  maxItemsPlaceholder: NoMessageValues;
  uniqueItems: NoMessageValues;
  advancedHeader: NoMessageValues;
  minContainsLabel: NoMessageValues;
  minContainsDescription: NoMessageValues;
  minContainsPlaceholder: NoMessageValues;
  maxContainsLabel: NoMessageValues;
  maxContainsDescription: NoMessageValues;
  maxContainsPlaceholder: NoMessageValues;
}>({
  header: {
    id: 'schemaBuilder.constraints.array.header',
    defaultMessage: 'Array Constraints',
    description:
      'Heading of the group of constraint fields shown in the attribute inspector of the schema builder for a list (array) attribute.',
  },
  minItemsLabel: {
    id: 'schemaBuilder.constraints.array.minItemsLabel',
    defaultMessage: 'Min Items',
    description:
      'Label of the field for the minimum number of items of a list attribute (the JSON Schema minItems keyword) in the schema builder.',
  },
  minItemsDescription: {
    id: 'schemaBuilder.constraints.array.minItemsDescription',
    defaultMessage:
      'Minimum number of items required in the array. Leave empty for no floor. In Advanced extraction this is a hard floor enforced while the agent works — and per shard when the section is sharded, which it is on the shipped defaults — so a floor a document (or one shard) cannot reach fails extraction and keeps no rows. Set only a floor you are willing to fail on; to be warned instead, leave this empty and rely on the extraction setting "Truncated list outcome" (default: warn), which is evaluated once on the merged section and keeps the rows it did extract.',
    description:
      'Help under the Min Items field of a list attribute in the schema builder. Advanced extraction is a mode of the extraction setting; a shard is a part of a long section handled separately; "Truncated list outcome" is the label of an extraction setting of the configuration editor and "warn" its default value; keep them worded as there.',
  },
  minItemsPlaceholder: {
    id: 'schemaBuilder.constraints.array.minItemsPlaceholder',
    defaultMessage: 'empty = no floor',
    description: 'Placeholder of the empty Min Items field of a list attribute in the schema builder.',
  },
  maxItemsLabel: {
    id: 'schemaBuilder.constraints.array.maxItemsLabel',
    defaultMessage: 'Max Items',
    description:
      'Label of the field for the maximum number of items of a list attribute (the JSON Schema maxItems keyword) in the schema builder.',
  },
  maxItemsDescription: {
    id: 'schemaBuilder.constraints.array.maxItemsDescription',
    defaultMessage: 'Maximum number of items allowed in the array. Leave empty for unlimited.',
    description: 'Help under the Max Items field of a list attribute in the schema builder.',
  },
  maxItemsPlaceholder: {
    id: 'schemaBuilder.constraints.array.maxItemsPlaceholder',
    defaultMessage: 'e.g., 10',
    description: 'Example shown in the empty Max Items field of a list attribute in the schema builder. The number is an example.',
  },
  uniqueItems: {
    id: 'schemaBuilder.constraints.array.uniqueItems',
    defaultMessage: 'Unique Items (all array elements must be unique, no duplicates allowed)',
    description:
      'Text of the checkbox that requires the items of a list attribute to be distinct (the JSON Schema uniqueItems keyword) in the schema builder.',
  },
  advancedHeader: {
    id: 'schemaBuilder.constraints.array.advancedHeader',
    defaultMessage: 'Advanced: Pattern Matching (Contains)',
    description:
      'Header of the collapsed section holding the contains rule of a list attribute in the schema builder. "Contains" is the JSON Schema keyword.',
  },
  minContainsLabel: {
    id: 'schemaBuilder.constraints.array.minContainsLabel',
    defaultMessage: 'Min Contains',
    description:
      'Label of the field for the minimum number of items that must match the contains rule of a list attribute (the JSON Schema minContains keyword) in the schema builder.',
  },
  minContainsDescription: {
    id: 'schemaBuilder.constraints.array.minContainsDescription',
    defaultMessage: 'Minimum number of items that must match the contains schema. Leave empty for at least 1.',
    description: 'Help under the Min Contains field of a list attribute in the schema builder.',
  },
  minContainsPlaceholder: {
    id: 'schemaBuilder.constraints.array.minContainsPlaceholder',
    defaultMessage: 'e.g., 2',
    description: 'Example shown in the empty Min Contains field of a list attribute in the schema builder. The number is an example.',
  },
  maxContainsLabel: {
    id: 'schemaBuilder.constraints.array.maxContainsLabel',
    defaultMessage: 'Max Contains',
    description:
      'Label of the field for the maximum number of items that can match the contains rule of a list attribute (the JSON Schema maxContains keyword) in the schema builder.',
  },
  maxContainsDescription: {
    id: 'schemaBuilder.constraints.array.maxContainsDescription',
    defaultMessage: 'Maximum number of items that can match the contains schema. Leave empty for unlimited.',
    description: 'Help under the Max Contains field of a list attribute in the schema builder.',
  },
  maxContainsPlaceholder: {
    id: 'schemaBuilder.constraints.array.maxContainsPlaceholder',
    defaultMessage: 'e.g., 5',
    description: 'Example shown in the empty Max Contains field of a list attribute in the schema builder. The number is an example.',
  },
});

const ArrayConstraints = ({ attribute, onUpdate, availableClasses = [] }: ArrayConstraintsProps): React.JSX.Element | null => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  if (attribute.type !== 'array') return null;

  const handleContainsSchemaChange = (schema: Record<string, unknown> | null): void => {
    if (!schema || Object.keys(schema).length === 0) {
      const updates = { ...attribute };
      delete updates.contains;
      delete updates.minContains;
      delete updates.maxContains;
      onUpdate(updates);
      return;
    }

    onUpdate({ contains: schema });
  };

  return (
    <>
      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.header)}</Header>

      <FormField label={intl.formatMessage(messages.minItemsLabel)} description={intl.formatMessage(messages.minItemsDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.minItems?.toString() || ''}
          onChange={({ detail }) => onUpdate({ minItems: detail.value ? parseInt(detail.value, 10) : undefined })}
          placeholder={intl.formatMessage(messages.minItemsPlaceholder)}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.maxItemsLabel)} description={intl.formatMessage(messages.maxItemsDescription)}>
        <Input
          readOnly={readOnly}
          type="number"
          value={attribute.maxItems?.toString() || ''}
          onChange={({ detail }) => onUpdate({ maxItems: detail.value ? parseInt(detail.value, 10) : undefined })}
          placeholder={intl.formatMessage(messages.maxItemsPlaceholder)}
        />
      </FormField>

      <Checkbox
        readOnly={readOnly}
        checked={attribute.uniqueItems || false}
        onChange={({ detail }) => onUpdate({ uniqueItems: detail.checked || undefined })}
      >
        {intl.formatMessage(messages.uniqueItems)}
      </Checkbox>

      <ExpandableSection headerText={intl.formatMessage(messages.advancedHeader)} variant="footer">
        <SpaceBetween size="m">
          <ContainsSchemaBuilder
            containsSchema={attribute.contains}
            onChange={handleContainsSchemaChange}
            availableClasses={availableClasses}
          />

          {attribute.contains && (
            <>
              <FormField
                label={intl.formatMessage(messages.minContainsLabel)}
                description={intl.formatMessage(messages.minContainsDescription)}
              >
                <Input
                  readOnly={readOnly}
                  type="number"
                  value={attribute.minContains?.toString() || ''}
                  onChange={({ detail }) =>
                    onUpdate({
                      minContains: detail.value ? parseInt(detail.value, 10) : undefined,
                    })
                  }
                  placeholder={intl.formatMessage(messages.minContainsPlaceholder)}
                />
              </FormField>

              <FormField
                label={intl.formatMessage(messages.maxContainsLabel)}
                description={intl.formatMessage(messages.maxContainsDescription)}
              >
                <Input
                  readOnly={readOnly}
                  type="number"
                  value={attribute.maxContains?.toString() || ''}
                  onChange={({ detail }) =>
                    onUpdate({
                      maxContains: detail.value ? parseInt(detail.value, 10) : undefined,
                    })
                  }
                  placeholder={intl.formatMessage(messages.maxContainsPlaceholder)}
                />
              </FormField>
            </>
          )}
        </SpaceBetween>
      </ExpandableSection>
    </>
  );
};

export default ArrayConstraints;
