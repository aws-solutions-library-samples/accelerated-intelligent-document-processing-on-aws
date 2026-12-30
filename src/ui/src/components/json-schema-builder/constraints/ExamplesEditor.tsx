import React, { useState } from 'react';
import { createIntl, defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Box,
  SpaceBetween,
  Header,
  FormField,
  Input,
  Textarea,
  Button,
  ExpandableSection,
  Alert,
  Container,
  ColumnLayout,
} from '@cloudscape-design/components';
import { X_AWS_IDP_ATTRIBUTES_PROMPT, X_AWS_IDP_CLASS_PROMPT, X_AWS_IDP_IMAGE_PATH } from '../../../constants/schemaConstants';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

// Words the defaults this file stores, which stay English.
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/**
 * A few-shot example entry inside a class's `x-aws-idp-examples` array.
 *
 * Fields are keyed by their canonical `x-aws-idp-*` names. The legacy camelCase
 * names (`classPrompt` / `attributesPrompt` / `imagePath`) are still read, since
 * older configs — and every config written by earlier versions of this editor —
 * use them.
 */
type Example = Record<string, unknown>;

/** Canonical key for each editable field, with its legacy alias. */
const FIELD_KEYS = {
  classPrompt: { canonical: X_AWS_IDP_CLASS_PROMPT, legacy: 'classPrompt' },
  attributesPrompt: { canonical: X_AWS_IDP_ATTRIBUTES_PROMPT, legacy: 'attributesPrompt' },
  imagePath: { canonical: X_AWS_IDP_IMAGE_PATH, legacy: 'imagePath' },
} as const;

type FieldName = keyof typeof FIELD_KEYS;

/** Read a field, preferring the canonical key and falling back to the legacy one. */
const readField = (example: Example, field: FieldName): string => {
  const { canonical, legacy } = FIELD_KEYS[field];
  return (example[canonical] ?? example[legacy] ?? '') as string;
};

/**
 * Set a field using the canonical key, dropping the legacy alias so an edited
 * example does not end up carrying both spellings.
 */
const writeField = (example: Example, field: FieldName, value: string): Example => {
  const { canonical, legacy } = FIELD_KEYS[field];
  const updated: Example = { ...example, [canonical]: value };
  delete updated[legacy];
  return updated;
};

interface ExamplesEditorProps {
  examples?: Example[];
  onChange: (examples: Example[]) => void;
}

const messages = defineMessages<{
  addDescription: NoMessageValues;
  addExample: NoMessageValues;
  header: { readonly count: number };
  noneHeader: NoMessageValues;
  noneBody: NoMessageValues;
  defaultName: { readonly number: number };
  removeExample: NoMessageValues;
  nameLabel: NoMessageValues;
  nameHelp: NoMessageValues;
  namePlaceholder: NoMessageValues;
  classPromptLabel: NoMessageValues;
  classPromptHelp: NoMessageValues;
  classPromptPlaceholder: NoMessageValues;
  attributesPromptLabel: NoMessageValues;
  attributesPromptHelp: NoMessageValues;
  attributesPromptPlaceholder: NoMessageValues;
  imagePathLabel: NoMessageValues;
  imagePathHelp: NoMessageValues;
  imagePathPlaceholder: NoMessageValues;
  classificationService: NoMessageValues;
  extractionService: NoMessageValues;
  classificationUses: { readonly code: MessageTag };
  extractionUses: { readonly code: MessageTag };
  note: { readonly code: MessageTag };
}>({
  addDescription: {
    id: 'schemaBuilder.constraints.examples.addDescription',
    defaultMessage: 'Add few-shot examples to improve classification and extraction accuracy',
    description: 'Description under the Few-Shot Examples heading of a document class in the schema builder.',
  },
  addExample: {
    id: 'schemaBuilder.constraints.examples.addExample',
    defaultMessage: 'Add Example',
    description: 'Button under the Few-Shot Examples heading of a document class that adds one example in the schema builder.',
  },
  header: {
    id: 'schemaBuilder.constraints.examples.header',
    defaultMessage: 'Few-Shot Examples ({count})',
    description:
      'Heading of the few-shot examples section of a document class in the schema builder. {count} is how many examples the class has.',
  },
  noneHeader: {
    id: 'schemaBuilder.constraints.examples.noneHeader',
    defaultMessage: 'No examples defined',
    description: 'Header of the notice shown when a document class has no few-shot examples, in the schema builder.',
  },
  noneBody: {
    id: 'schemaBuilder.constraints.examples.noneBody',
    defaultMessage:
      'Add examples to provide the model with sample inputs and expected outputs. Examples help improve accuracy for both classification and extraction tasks.',
    description: 'Body of the notice shown when a document class has no few-shot examples, in the schema builder.',
  },
  defaultName: {
    id: 'schemaBuilder.constraints.examples.defaultName',
    defaultMessage: 'Example {number}',
    description:
      'Heading of a few-shot example that has no name, in the schema builder. A new example is stored with this name in English, whatever the UI language, as page types keep their English default. {number} is its position in the list, starting at 1.',
  },
  removeExample: {
    id: 'schemaBuilder.constraints.examples.removeExample',
    defaultMessage: 'Remove example',
    description: 'Accessible label of the icon button that deletes one few-shot example of a document class, in the schema builder.',
  },
  nameLabel: {
    id: 'schemaBuilder.constraints.examples.nameLabel',
    defaultMessage: 'Example Name',
    description: 'Label of the name field of a few-shot example in the schema builder.',
  },
  nameHelp: {
    id: 'schemaBuilder.constraints.examples.nameHelp',
    defaultMessage: 'Unique identifier for this example',
    description: 'Help under the Example Name field of a few-shot example in the schema builder.',
  },
  namePlaceholder: {
    id: 'schemaBuilder.constraints.examples.namePlaceholder',
    defaultMessage: 'e.g., Invoice Example 1',
    description: 'Example shown in the empty Example Name field of a few-shot example in the schema builder.',
  },
  classPromptLabel: {
    id: 'schemaBuilder.constraints.examples.classPromptLabel',
    defaultMessage: 'Classification Prompt (x-aws-idp-class-prompt)',
    description:
      'Label of the field holding the classification prompt of a few-shot example in the schema builder. x-aws-idp-class-prompt is the name of the stored key and stays as it is.',
  },
  classPromptHelp: {
    id: 'schemaBuilder.constraints.examples.classPromptHelp',
    defaultMessage:
      'Used by classification service to identify document type. Describe what makes this example match this class. Left empty, this example is skipped for classification.',
    description: 'Help under the Classification Prompt field of a few-shot example in the schema builder.',
  },
  classPromptPlaceholder: {
    id: 'schemaBuilder.constraints.examples.classPromptPlaceholder',
    defaultMessage:
      "This is an example of the class 'Invoice'. Key characteristics: Has invoice number, date, line items, and total amount.",
    description:
      'Example text shown in the empty Classification Prompt field of a few-shot example in the schema builder. "Invoice" is a sample class name.',
  },
  attributesPromptLabel: {
    id: 'schemaBuilder.constraints.examples.attributesPromptLabel',
    defaultMessage: 'Extraction Prompt (x-aws-idp-attributes-prompt)',
    description:
      'Label of the field holding the extraction prompt of a few-shot example in the schema builder. x-aws-idp-attributes-prompt is the name of the stored key and stays as it is.',
  },
  attributesPromptHelp: {
    id: 'schemaBuilder.constraints.examples.attributesPromptHelp',
    defaultMessage:
      'Used by extraction service to extract field values. Show expected output format and values. Left empty, this example is skipped for extraction.',
    description: 'Help under the Extraction Prompt field of a few-shot example in the schema builder.',
  },
  attributesPromptPlaceholder: {
    id: 'schemaBuilder.constraints.examples.attributesPromptPlaceholder',
    defaultMessage: 'Expected attributes are:',
    description:
      'First line of the example text shown in the empty Extraction Prompt field of a few-shot example in the schema builder. A JSON object with sample data follows it on the next lines and is not part of this message.',
  },
  imagePathLabel: {
    id: 'schemaBuilder.constraints.examples.imagePathLabel',
    defaultMessage: 'Image Path (x-aws-idp-image-path)',
    description:
      'Label of the field holding the image location of a few-shot example in the schema builder. x-aws-idp-image-path is the name of the stored key and stays as it is.',
  },
  imagePathHelp: {
    id: 'schemaBuilder.constraints.examples.imagePathHelp',
    defaultMessage:
      'S3 URI in the Configuration bucket (s3://configuration-bucket/path), or a key or folder in that bucket. Supports folders for multiple images. Images in other buckets are not read; if the path cannot be read, the example is still sent as text.',
    description:
      'Help under the Image Path field of a few-shot example in the schema builder. s3://configuration-bucket/path is a sample location and stays as it is.',
  },
  imagePathPlaceholder: {
    id: 'schemaBuilder.constraints.examples.imagePathPlaceholder',
    defaultMessage: 's3://configuration-bucket/examples/invoice-1.png or config_library/examples/',
    description:
      'Example shown in the empty Image Path field of a few-shot example in the schema builder. The two locations are samples and stay as they are; "or" joins them.',
  },
  classificationService: {
    id: 'schemaBuilder.constraints.examples.classificationService',
    defaultMessage: 'Classification Service',
    description:
      'Title, in the notice under a few-shot example in the schema builder, of the column naming the keys the classification service uses.',
  },
  extractionService: {
    id: 'schemaBuilder.constraints.examples.extractionService',
    defaultMessage: 'Extraction Service',
    description:
      'Title, in the notice under a few-shot example in the schema builder, of the column naming the keys the extraction service uses.',
  },
  classificationUses: {
    id: 'schemaBuilder.constraints.examples.classificationUses',
    defaultMessage: 'Uses <code>x-aws-idp-class-prompt</code> and <code>x-aws-idp-image-path</code>',
    description:
      'Line under the Classification Service title in the notice under a few-shot example in the schema builder. The <code> tags mark stored key names, which stay as they are.',
  },
  extractionUses: {
    id: 'schemaBuilder.constraints.examples.extractionUses',
    defaultMessage: 'Uses <code>x-aws-idp-attributes-prompt</code> and <code>x-aws-idp-image-path</code>',
    description:
      'Line under the Extraction Service title in the notice under a few-shot example in the schema builder. The <code> tags mark stored key names, which stay as they are.',
  },
  note: {
    id: 'schemaBuilder.constraints.examples.note',
    defaultMessage:
      "Each service only sends examples that have its own prompt filled in, and only when the corresponding task prompt contains the <code>'{'FEW_SHOT_EXAMPLES'}'</code> placeholder (present in the shipped prompts).",
    description:
      'Note at the bottom of the notice under a few-shot example in the schema builder. The <code> tags mark the prompt placeholder {FEW_SHOT_EXAMPLES}, braces included, which stays exactly as written.',
  },
});

/**
 * The JSON object of sample data that follows the first line of the Extraction Prompt placeholder: data, written the
 * same in every language and shown as it is (a catalog message would lose its line breaks, which the extraction
 * collapses). Shown, so its name is not ALL-CAPS and the string-debt gate counts it.
 */
const attributesPromptExampleJson = '{\n  "invoiceNumber": "INV-2024-001",\n  "date": "2024-01-15",\n  "total": 1250.00\n}';

const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;

/**
 * ExamplesEditor Component
 *
 * Manages few-shot examples for classification and extraction.
 * Examples are stored in the x-aws-idp-examples array with:
 * - name: Example identifier
 * - x-aws-idp-class-prompt: Classification prompt (used by classification service)
 * - x-aws-idp-attributes-prompt: Extraction prompt (used by extraction service)
 * - x-aws-idp-image-path: S3 path or local path to example image(s)
 *
 * Legacy camelCase keys are read for backward compatibility; edits are written
 * back using the canonical `x-aws-idp-*` keys.
 */
const ExamplesEditor = ({ examples = [], onChange }: ExamplesEditorProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  const [expandedSections, setExpandedSections] = useState<Record<number, boolean>>({});

  const handleAddExample = (): void => {
    const newExample: Example = {
      id: crypto.randomUUID(),
      // Stored in the configuration, so in English whatever the UI language, as PageTypesEditor's default is.
      name: englishIntl.formatMessage(messages.defaultName, { number: examples.length + 1 }),
      [X_AWS_IDP_CLASS_PROMPT]: '',
      [X_AWS_IDP_ATTRIBUTES_PROMPT]: '',
      [X_AWS_IDP_IMAGE_PATH]: '',
    };
    onChange([...examples, newExample]);
    // Auto-expand the new example
    setExpandedSections({
      ...expandedSections,
      [examples.length]: true,
    });
  };

  const handleUpdateName = (index: number, value: string): void => {
    const updated = [...examples];
    updated[index] = { ...updated[index], name: value };
    onChange(updated);
  };

  const handleUpdateExample = (index: number, field: FieldName, value: string): void => {
    const updated = [...examples];
    updated[index] = writeField(updated[index], field, value);
    onChange(updated);
  };

  const handleDeleteExample = (index: number): void => {
    const updated = examples.filter((_, i) => i !== index);
    onChange(updated);
    // Clean up expanded state
    const newExpanded = { ...expandedSections };
    delete newExpanded[index];
    setExpandedSections(newExpanded);
  };

  const toggleSection = (index: number): void => {
    setExpandedSections({
      ...expandedSections,
      [index]: !expandedSections[index],
    });
  };

  return (
    <SpaceBetween size="m">
      <Box>
        <SpaceBetween size="xs">
          <Header
            {...({ variant: 'h4' } as Record<string, unknown>)}
            description={intl.formatMessage(messages.addDescription)}
            actions={
              readOnly ? undefined : (
                <Button iconName="add-plus" onClick={handleAddExample}>
                  {intl.formatMessage(messages.addExample)}
                </Button>
              )
            }
          >
            {intl.formatMessage(messages.header, { count: examples.length })}
          </Header>

          {examples.length === 0 && (
            <Alert type="info" header={intl.formatMessage(messages.noneHeader)}>
              {intl.formatMessage(messages.noneBody)}
            </Alert>
          )}
        </SpaceBetween>
      </Box>

      {examples.map((example, index) => {
        // Use stable ID as key to prevent focus loss on content changes
        const stableKey = (example.id as string) || `example-${index}`;
        return (
          <ExpandableSection
            key={stableKey}
            headerText={(example.name as string) || intl.formatMessage(messages.defaultName, { number: index + 1 })}
            expanded={expandedSections[index] || false}
            onChange={() => toggleSection(index)}
            headerActions={
              readOnly ? undefined : (
                <Button
                  iconName="remove"
                  variant="icon"
                  ariaLabel={intl.formatMessage(messages.removeExample)}
                  onClick={(e) => {
                    e.stopPropagation();
                    handleDeleteExample(index);
                  }}
                />
              )
            }
          >
            <Container>
              <SpaceBetween size="m">
                <FormField label={intl.formatMessage(messages.nameLabel)} description={intl.formatMessage(messages.nameHelp)}>
                  <Input
                    readOnly={readOnly}
                    value={(example.name as string) || ''}
                    onChange={({ detail }) => handleUpdateName(index, detail.value)}
                    placeholder={intl.formatMessage(messages.namePlaceholder)}
                  />
                </FormField>

                <FormField
                  label={intl.formatMessage(messages.classPromptLabel)}
                  description={intl.formatMessage(messages.classPromptHelp)}
                  stretch
                >
                  <Textarea
                    readOnly={readOnly}
                    value={readField(example, 'classPrompt')}
                    onChange={({ detail }) => handleUpdateExample(index, 'classPrompt', detail.value)}
                    placeholder={intl.formatMessage(messages.classPromptPlaceholder)}
                    rows={4}
                  />
                </FormField>

                <FormField
                  label={intl.formatMessage(messages.attributesPromptLabel)}
                  description={intl.formatMessage(messages.attributesPromptHelp)}
                  stretch
                >
                  <Textarea
                    readOnly={readOnly}
                    value={readField(example, 'attributesPrompt')}
                    onChange={({ detail }) => handleUpdateExample(index, 'attributesPrompt', detail.value)}
                    placeholder={[intl.formatMessage(messages.attributesPromptPlaceholder), attributesPromptExampleJson].join('\n')}
                    rows={8}
                  />
                </FormField>

                <FormField
                  label={intl.formatMessage(messages.imagePathLabel)}
                  description={intl.formatMessage(messages.imagePathHelp)}
                  stretch
                >
                  <Input
                    readOnly={readOnly}
                    value={readField(example, 'imagePath')}
                    onChange={({ detail }) => handleUpdateExample(index, 'imagePath', detail.value)}
                    placeholder={intl.formatMessage(messages.imagePathPlaceholder)}
                  />
                </FormField>

                <Alert type="info">
                  <ColumnLayout columns={2} variant="text-grid">
                    <div>
                      <Box variant="strong">{intl.formatMessage(messages.classificationService)}</Box>
                      <Box variant="p">
                        <FormattedMessage {...messages.classificationUses} values={{ code }} />
                      </Box>
                    </div>
                    <div>
                      <Box variant="strong">{intl.formatMessage(messages.extractionService)}</Box>
                      <Box variant="p">
                        <FormattedMessage {...messages.extractionUses} values={{ code }} />
                      </Box>
                    </div>
                  </ColumnLayout>
                  <Box variant="p" margin={{ top: 'xs' }}>
                    <FormattedMessage {...messages.note} values={{ code }} />
                  </Box>
                </Alert>
              </SpaceBetween>
            </Container>
          </ExpandableSection>
        );
      })}
    </SpaceBetween>
  );
};

export default ExamplesEditor;
