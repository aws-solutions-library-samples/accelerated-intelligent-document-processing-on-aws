import React, { useState, useEffect } from 'react';
import { defineMessages, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { FormField, Select, Input, RadioGroup, SpaceBetween, Textarea, ExpandableSection } from '@cloudscape-design/components';
import { refNode } from '../utils/schemaHelpers';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

interface ContainsSchema {
  $ref?: string;
  type?: string;
  properties?: Record<string, Record<string, unknown>>;
  required?: string[];
  [key: string]: unknown;
}

interface AvailableClass {
  name: string;
  id?: string;
  description?: string;
}

interface ConditionOption {
  label: MessageDescriptor;
  value: string;
  description: MessageDescriptor;
}

interface ContainsSchemaBuilderProps {
  containsSchema?: ContainsSchema | null;
  onChange: (schema: ContainsSchema | null) => void;
  availableClasses?: AvailableClass[];
}

const messages = defineMessages<{
  conditionConst: NoMessageValues;
  conditionConstDescription: NoMessageValues;
  conditionMinimum: NoMessageValues;
  conditionMinimumDescription: NoMessageValues;
  conditionMaximum: NoMessageValues;
  conditionMaximumDescription: NoMessageValues;
  conditionPattern: NoMessageValues;
  conditionPatternDescription: NoMessageValues;
  conditionEnum: NoMessageValues;
  conditionEnumDescription: NoMessageValues;
  modeLabel: NoMessageValues;
  modeClass: NoMessageValues;
  modeClassDescription: NoMessageValues;
  modeProperty: NoMessageValues;
  modePropertyDescription: NoMessageValues;
  modeCustom: NoMessageValues;
  modeCustomDescription: NoMessageValues;
  selectClassLabel: NoMessageValues;
  selectClassHelp: NoMessageValues;
  selectClassPlaceholder: NoMessageValues;
  selectClassEmpty: NoMessageValues;
  classOptionDescription: { readonly name: string };
  propertyNameLabel: NoMessageValues;
  propertyNameHelp: NoMessageValues;
  propertyNamePlaceholder: NoMessageValues;
  conditionLabel: NoMessageValues;
  conditionHelp: NoMessageValues;
  valueLabel: NoMessageValues;
  valueHelpEnum: NoMessageValues;
  valueHelpOther: NoMessageValues;
  valuePlaceholderEnum: NoMessageValues;
  valuePlaceholderOther: NoMessageValues;
  customLabel: NoMessageValues;
  customHelp: NoMessageValues;
  previewHeader: NoMessageValues;
}>({
  conditionConst: {
    id: 'schemaBuilder.constraints.contains.conditionConst',
    defaultMessage: 'Equals (const)',
    description:
      'Option of the Condition drop-down of the contains rule of a list attribute in the schema builder: the item property must equal a value. const is the JSON Schema keyword.',
  },
  conditionConstDescription: {
    id: 'schemaBuilder.constraints.contains.conditionConstDescription',
    defaultMessage: 'Exact value match',
    description: 'Explanation under the Equals (const) option of the Condition drop-down in the schema builder.',
  },
  conditionMinimum: {
    id: 'schemaBuilder.constraints.contains.conditionMinimum',
    defaultMessage: 'Minimum',
    description:
      'Option of the Condition drop-down of the contains rule of a list attribute in the schema builder: the item property is at least a value.',
  },
  conditionMinimumDescription: {
    id: 'schemaBuilder.constraints.contains.conditionMinimumDescription',
    defaultMessage: 'Minimum value (for numbers)',
    description: 'Explanation under the Minimum option of the Condition drop-down in the schema builder.',
  },
  conditionMaximum: {
    id: 'schemaBuilder.constraints.contains.conditionMaximum',
    defaultMessage: 'Maximum',
    description:
      'Option of the Condition drop-down of the contains rule of a list attribute in the schema builder: the item property is at most a value.',
  },
  conditionMaximumDescription: {
    id: 'schemaBuilder.constraints.contains.conditionMaximumDescription',
    defaultMessage: 'Maximum value (for numbers)',
    description: 'Explanation under the Maximum option of the Condition drop-down in the schema builder.',
  },
  conditionPattern: {
    id: 'schemaBuilder.constraints.contains.conditionPattern',
    defaultMessage: 'Pattern (regex)',
    description:
      'Option of the Condition drop-down of the contains rule of a list attribute in the schema builder: the item property matches a regular expression.',
  },
  conditionPatternDescription: {
    id: 'schemaBuilder.constraints.contains.conditionPatternDescription',
    defaultMessage: 'Regular expression match',
    description: 'Explanation under the Pattern (regex) option of the Condition drop-down in the schema builder.',
  },
  conditionEnum: {
    id: 'schemaBuilder.constraints.contains.conditionEnum',
    defaultMessage: 'One of (enum)',
    description:
      'Option of the Condition drop-down of the contains rule of a list attribute in the schema builder: the item property is one of a list of values. enum is the JSON Schema keyword.',
  },
  conditionEnumDescription: {
    id: 'schemaBuilder.constraints.contains.conditionEnumDescription',
    defaultMessage: 'Comma-separated list of values',
    description: 'Explanation under the One of (enum) option of the Condition drop-down in the schema builder.',
  },
  modeLabel: {
    id: 'schemaBuilder.constraints.contains.modeLabel',
    defaultMessage: 'Contains Validation Mode',
    description:
      'Label of the choice of how the contains rule of a list attribute is written, in the schema builder. "Contains" is the JSON Schema keyword.',
  },
  modeClass: {
    id: 'schemaBuilder.constraints.contains.modeClass',
    defaultMessage: 'Match existing class',
    description: 'Option of the Contains Validation Mode choice in the schema builder: items must match a class.',
  },
  modeClassDescription: {
    id: 'schemaBuilder.constraints.contains.modeClassDescription',
    defaultMessage: 'Array must contain items that match a defined class',
    description: 'Explanation under the Match existing class option of the Contains Validation Mode choice in the schema builder.',
  },
  modeProperty: {
    id: 'schemaBuilder.constraints.contains.modeProperty',
    defaultMessage: 'Match property values',
    description: 'Option of the Contains Validation Mode choice in the schema builder: items must have given property values.',
  },
  modePropertyDescription: {
    id: 'schemaBuilder.constraints.contains.modePropertyDescription',
    defaultMessage: 'Array must contain items with specific property values',
    description: 'Explanation under the Match property values option of the Contains Validation Mode choice in the schema builder.',
  },
  modeCustom: {
    id: 'schemaBuilder.constraints.contains.modeCustom',
    defaultMessage: 'Custom JSON Schema',
    description: 'Option of the Contains Validation Mode choice in the schema builder: the rule is written as JSON Schema.',
  },
  modeCustomDescription: {
    id: 'schemaBuilder.constraints.contains.modeCustomDescription',
    defaultMessage: 'Advanced: Define custom validation schema',
    description: 'Explanation under the Custom JSON Schema option of the Contains Validation Mode choice in the schema builder.',
  },
  selectClassLabel: {
    id: 'schemaBuilder.constraints.contains.selectClassLabel',
    defaultMessage: 'Select Class',
    description: 'Label of the drop-down that picks the class the items of a list attribute must match, in the schema builder.',
  },
  selectClassHelp: {
    id: 'schemaBuilder.constraints.contains.selectClassHelp',
    defaultMessage: 'Choose a class definition that array items must match',
    description: 'Help under the Select Class drop-down in the schema builder.',
  },
  selectClassPlaceholder: {
    id: 'schemaBuilder.constraints.contains.selectClassPlaceholder',
    defaultMessage: 'Select a class...',
    description: 'Placeholder of the Select Class drop-down in the schema builder.',
  },
  selectClassEmpty: {
    id: 'schemaBuilder.constraints.contains.selectClassEmpty',
    defaultMessage: 'No classes available',
    description: 'Text of the Select Class drop-down in the schema builder when there is no class to pick.',
  },
  classOptionDescription: {
    id: 'schemaBuilder.constraints.contains.classOptionDescription',
    defaultMessage: 'Reference {name} class',
    description:
      'Description under a class option of the Select Class drop-down in the schema builder when the class has no description. {name} is the class name, shown as stored.',
  },
  propertyNameLabel: {
    id: 'schemaBuilder.constraints.contains.propertyNameLabel',
    defaultMessage: 'Property Name',
    description: 'Label of the field holding the name of the item property the contains rule checks, in the schema builder.',
  },
  propertyNameHelp: {
    id: 'schemaBuilder.constraints.contains.propertyNameHelp',
    defaultMessage: 'Name of the property to check in array items',
    description: 'Help under the Property Name field of the contains rule in the schema builder.',
  },
  propertyNamePlaceholder: {
    id: 'schemaBuilder.constraints.contains.propertyNamePlaceholder',
    defaultMessage: 'e.g., Status, Type, Category',
    description: 'Example shown in the empty Property Name field of the contains rule in the schema builder. The three names are samples.',
  },
  conditionLabel: {
    id: 'schemaBuilder.constraints.contains.conditionLabel',
    defaultMessage: 'Condition',
    description: 'Label of the drop-down that picks the kind of check of the contains rule, in the schema builder.',
  },
  conditionHelp: {
    id: 'schemaBuilder.constraints.contains.conditionHelp',
    defaultMessage: 'Type of validation to apply',
    description: 'Help under the Condition drop-down of the contains rule in the schema builder.',
  },
  valueLabel: {
    id: 'schemaBuilder.constraints.contains.valueLabel',
    defaultMessage: 'Value',
    description: 'Label of the field holding the value the contains rule compares with, in the schema builder.',
  },
  valueHelpEnum: {
    id: 'schemaBuilder.constraints.contains.valueHelpEnum',
    defaultMessage: 'Comma-separated list of allowed values',
    description: 'Help under the Value field of the contains rule when the condition is One of (enum), in the schema builder.',
  },
  valueHelpOther: {
    id: 'schemaBuilder.constraints.contains.valueHelpOther',
    defaultMessage: 'Value to match against',
    description: 'Help under the Value field of the contains rule in the schema builder.',
  },
  valuePlaceholderEnum: {
    id: 'schemaBuilder.constraints.contains.valuePlaceholderEnum',
    defaultMessage: 'e.g., approved, pending, rejected',
    description:
      'Example shown in the empty Value field of the contains rule when the condition is One of (enum), in the schema builder. The words are sample values.',
  },
  valuePlaceholderOther: {
    id: 'schemaBuilder.constraints.contains.valuePlaceholderOther',
    defaultMessage: 'e.g., approved',
    description: 'Example shown in the empty Value field of the contains rule in the schema builder. The word is a sample value.',
  },
  customLabel: {
    id: 'schemaBuilder.constraints.contains.customLabel',
    defaultMessage: 'Custom Contains Schema',
    description: 'Label of the field holding the contains rule written as JSON Schema, in the schema builder.',
  },
  customHelp: {
    id: 'schemaBuilder.constraints.contains.customHelp',
    defaultMessage: 'JSON Schema that array items must match. Changes applied when valid JSON is entered.',
    description: 'Help under the Custom Contains Schema field in the schema builder.',
  },
  previewHeader: {
    id: 'schemaBuilder.constraints.contains.previewHeader',
    defaultMessage: 'Preview Generated Schema',
    description: 'Header of the collapsed section showing the JSON Schema the contains rule produces, in the schema builder.',
  },
});

/**
 * The placeholder of the custom schema field: a JSON document, code written the same in every language, shown as it
 * is. Shown, so its name is not ALL-CAPS and the string-debt gate counts it.
 */
const customSchemaPlaceholder = '{"type": "object", "properties": {"Status": {"const": "approved"}}}';

const CONDITION_OPTIONS: ConditionOption[] = [
  { label: messages.conditionConst, value: 'const', description: messages.conditionConstDescription },
  { label: messages.conditionMinimum, value: 'minimum', description: messages.conditionMinimumDescription },
  { label: messages.conditionMaximum, value: 'maximum', description: messages.conditionMaximumDescription },
  { label: messages.conditionPattern, value: 'pattern', description: messages.conditionPatternDescription },
  { label: messages.conditionEnum, value: 'enum', description: messages.conditionEnumDescription },
];

const buildConditionSchema = (property: string, condition: string, value: string): ContainsSchema | null => {
  if (!property || !value) return null;

  const baseSchema: ContainsSchema = {
    type: 'object',
    properties: {},
    required: [property],
  };

  switch (condition) {
    case 'const':
      baseSchema.properties![property] = { const: value };
      break;
    case 'minimum':
      baseSchema.properties![property] = { type: 'number', minimum: parseFloat(value) };
      break;
    case 'maximum':
      baseSchema.properties![property] = { type: 'number', maximum: parseFloat(value) };
      break;
    case 'pattern':
      baseSchema.properties![property] = { type: 'string', pattern: value };
      break;
    case 'enum':
      baseSchema.properties![property] = {
        enum: value
          .split(',')
          .map((v) => v.trim())
          .filter((v) => v),
      };
      break;
    default:
      baseSchema.properties![property] = { const: value };
  }

  return baseSchema;
};

const detectMode = (containsSchema: ContainsSchema | null | undefined): string => {
  if (!containsSchema) return 'property';
  if (containsSchema.$ref) return 'class';

  // Check if it's a simple property match
  if (containsSchema.type === 'object' && containsSchema.properties && Object.keys(containsSchema.properties).length === 1) {
    return 'property';
  }

  return 'custom';
};

const ContainsSchemaBuilder = ({
  containsSchema = null,
  onChange,
  availableClasses = [],
}: ContainsSchemaBuilderProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  const existingContains = containsSchema;
  const initialMode = detectMode(existingContains);

  const [mode, setMode] = useState(initialMode);
  const [selectedClass, setSelectedClass] = useState<string | null>(null);
  const [propertyName, setPropertyName] = useState('');
  // The chosen condition is kept by value: its label is formatted where it is shown, so it follows the language.
  const [conditionValue, setConditionValue] = useState<string>(CONDITION_OPTIONS[0].value);
  const [propertyValue, setPropertyValue] = useState('');
  const [customSchema, setCustomSchema] = useState(
    existingContains && initialMode === 'custom' ? JSON.stringify(existingContains, null, 2) : '',
  );

  // Initialize from existing schema
  useEffect(() => {
    if (existingContains) {
      if (existingContains.$ref) {
        const className = existingContains.$ref.replace('#/$defs/', '');
        setSelectedClass(className);
      } else if (
        existingContains.type === 'object' &&
        existingContains.properties &&
        Object.keys(existingContains.properties).length === 1
      ) {
        const propName = Object.keys(existingContains.properties)[0];
        const propSchema = existingContains.properties[propName] as Record<string, unknown>;
        setPropertyName(propName);

        if (propSchema.const !== undefined) {
          setConditionValue(CONDITION_OPTIONS[0].value);
          setPropertyValue(String(propSchema.const));
        } else if (propSchema.minimum !== undefined) {
          setConditionValue(CONDITION_OPTIONS[1].value);
          setPropertyValue(String(propSchema.minimum));
        } else if (propSchema.maximum !== undefined) {
          setConditionValue(CONDITION_OPTIONS[2].value);
          setPropertyValue(String(propSchema.maximum));
        } else if (propSchema.pattern) {
          setConditionValue(CONDITION_OPTIONS[3].value);
          setPropertyValue(propSchema.pattern as string);
        } else if (propSchema.enum) {
          setConditionValue(CONDITION_OPTIONS[4].value);
          setPropertyValue((propSchema.enum as unknown[]).join(', '));
        }
      }
    }
  }, [existingContains]);

  const handleModeChange = ({ detail }: { detail: { value: string } }): void => {
    setMode(detail.value);
    // Clear contains when switching modes
    onChange(null);
  };

  const handleClassSelect = ({ detail }: { detail: { selectedOption: { value?: string | null } } }): void => {
    const className = detail.selectedOption.value || '';
    setSelectedClass(className);
    // Guarded rather than interpolated: an empty selection produced a pointer to
    // `#/$defs/undefined`, which resolves to nothing.
    onChange(className ? refNode(className) : null);
  };

  const handlePropertyUpdate = (): void => {
    const schema = buildConditionSchema(propertyName, conditionValue, propertyValue);
    if (schema) {
      onChange(schema);
    }
  };

  const handleCustomSchemaChange = (value: string): void => {
    setCustomSchema(value);
    if (!value.trim()) {
      onChange(null);
      return;
    }

    try {
      const parsed = JSON.parse(value) as ContainsSchema;
      onChange(parsed);
    } catch {
      // Invalid JSON, don't update
    }
  };

  const classOptions =
    availableClasses?.map((cls) => ({
      label: cls.name,
      value: cls.name,
      description: cls.description || intl.formatMessage(messages.classOptionDescription, { name: cls.name }),
    })) || [];

  const conditionOptions = CONDITION_OPTIONS.map((option) => ({
    value: option.value,
    label: intl.formatMessage(option.label),
    description: intl.formatMessage(option.description),
  }));
  const condition = conditionOptions.find((option) => option.value === conditionValue) ?? conditionOptions[0];

  return (
    <SpaceBetween size="m">
      <FormField label={intl.formatMessage(messages.modeLabel)}>
        <RadioGroup
          readOnly={readOnly}
          value={mode}
          onChange={handleModeChange}
          items={[
            {
              value: 'class',
              label: intl.formatMessage(messages.modeClass),
              description: intl.formatMessage(messages.modeClassDescription),
            },
            {
              value: 'property',
              label: intl.formatMessage(messages.modeProperty),
              description: intl.formatMessage(messages.modePropertyDescription),
            },
            {
              value: 'custom',
              label: intl.formatMessage(messages.modeCustom),
              description: intl.formatMessage(messages.modeCustomDescription),
            },
          ]}
        />
      </FormField>

      {mode === 'class' && (
        <FormField label={intl.formatMessage(messages.selectClassLabel)} description={intl.formatMessage(messages.selectClassHelp)}>
          <Select
            readOnly={readOnly}
            selectedOption={selectedClass ? classOptions.find((opt) => opt.value === selectedClass) || null : null}
            onChange={handleClassSelect}
            options={classOptions}
            placeholder={intl.formatMessage(messages.selectClassPlaceholder)}
            empty={intl.formatMessage(messages.selectClassEmpty)}
          />
        </FormField>
      )}

      {mode === 'property' && (
        <SpaceBetween size="m">
          <FormField label={intl.formatMessage(messages.propertyNameLabel)} description={intl.formatMessage(messages.propertyNameHelp)}>
            <Input
              readOnly={readOnly}
              value={propertyName}
              onChange={({ detail }) => setPropertyName(detail.value)}
              onBlur={handlePropertyUpdate}
              placeholder={intl.formatMessage(messages.propertyNamePlaceholder)}
            />
          </FormField>

          <FormField label={intl.formatMessage(messages.conditionLabel)} description={intl.formatMessage(messages.conditionHelp)}>
            <Select
              readOnly={readOnly}
              selectedOption={condition}
              onChange={({ detail }) => {
                setConditionValue(detail.selectedOption.value ?? CONDITION_OPTIONS[0].value);
                handlePropertyUpdate();
              }}
              options={conditionOptions}
            />
          </FormField>

          <FormField
            label={intl.formatMessage(messages.valueLabel)}
            description={intl.formatMessage(conditionValue === 'enum' ? messages.valueHelpEnum : messages.valueHelpOther)}
          >
            <Input
              readOnly={readOnly}
              value={propertyValue}
              onChange={({ detail }) => setPropertyValue(detail.value)}
              onBlur={handlePropertyUpdate}
              placeholder={intl.formatMessage(conditionValue === 'enum' ? messages.valuePlaceholderEnum : messages.valuePlaceholderOther)}
            />
          </FormField>
        </SpaceBetween>
      )}

      {mode === 'custom' && (
        <FormField label={intl.formatMessage(messages.customLabel)} description={intl.formatMessage(messages.customHelp)}>
          <Textarea
            readOnly={readOnly}
            value={customSchema}
            onChange={({ detail }) => handleCustomSchemaChange(detail.value)}
            rows={8}
            placeholder={customSchemaPlaceholder}
          />
        </FormField>
      )}

      {containsSchema && (
        <ExpandableSection headerText={intl.formatMessage(messages.previewHeader)} variant="footer">
          <Textarea value={JSON.stringify(containsSchema, null, 2)} readOnly rows={6} />
        </ExpandableSection>
      )}
    </SpaceBetween>
  );
};

export default ContainsSchemaBuilder;
