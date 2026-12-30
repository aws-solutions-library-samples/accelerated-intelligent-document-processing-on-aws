import React, { useState } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { Alert, Box, Button, Container, ExpandableSection, FormField, Header, Input, SpaceBetween } from '@cloudscape-design/components';
import { X_AWS_IDP_PAGE_CONTENT_REGEX } from '../../../constants/schemaConstants';
import { useSchemaBuilderReadOnly } from '../../../contexts/schema-builder-read-only';

export interface PageTypeEntry {
  id?: string;
  name: string;
  description?: string;
  [X_AWS_IDP_PAGE_CONTENT_REGEX]?: string;
}

interface PageTypesEditorProps {
  pageTypes?: PageTypeEntry[];
  onChange: (pageTypes: PageTypeEntry[]) => void;
}

const messages = defineMessages<{
  addDescription: NoMessageValues;
  addPageType: NoMessageValues;
  header: { readonly count: number };
  noneHeader: NoMessageValues;
  noneBody: NoMessageValues;
  defaultName: { readonly number: number };
  removePageType: NoMessageValues;
  nameLabel: NoMessageValues;
  nameHelp: NoMessageValues;
  namePlaceholder: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionHelp: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
  regexLabel: NoMessageValues;
  regexHelp: NoMessageValues;
  regexPlaceholder: NoMessageValues;
}>({
  addDescription: {
    id: 'schemaBuilder.constraints.pageTypes.addDescription',
    defaultMessage:
      "Declare page sub-types this class can include. Each entry's regex is matched against per-page OCR text to detect which pages were submitted. Properties can declare 'Source Page Types' referencing names defined here.",
    description:
      'Description under the Page Types heading of a document class in the schema builder. "Source Page Types" is the label of a field of the attribute inspector; keep it worded as there.',
  },
  addPageType: {
    id: 'schemaBuilder.constraints.pageTypes.addPageType',
    defaultMessage: 'Add Page Type',
    description: 'Button under the Page Types heading of a document class that adds one page type in the schema builder.',
  },
  header: {
    id: 'schemaBuilder.constraints.pageTypes.header',
    defaultMessage: 'Page Types ({count})',
    description:
      'Heading of the page types section of a document class in the schema builder. {count} is how many page types the class declares.',
  },
  noneHeader: {
    id: 'schemaBuilder.constraints.pageTypes.noneHeader',
    defaultMessage: 'No page types defined',
    description: 'Header of the notice shown when a document class declares no page types, in the schema builder.',
  },
  noneBody: {
    id: 'schemaBuilder.constraints.pageTypes.noneBody',
    defaultMessage:
      'Add page types when this class can be submitted with optional sub-sections (e.g. an "International Transfers" supplement that may be omitted). When defined, properties that source from absent page types are marked as MISSING in extraction output instead of being silently empty.',
    description:
      'Body of the notice shown when a document class declares no page types, in the schema builder. "International Transfers" is a sample page type name; MISSING is a value of the extraction output and stays as it is.',
  },
  defaultName: {
    id: 'schemaBuilder.constraints.pageTypes.defaultName',
    defaultMessage: 'Page Type {number}',
    description:
      'Heading of a page type when it has no name, in the page types section of a document class in the schema builder. {number} is its position in the list, starting at 1.',
  },
  removePageType: {
    id: 'schemaBuilder.constraints.pageTypes.removePageType',
    defaultMessage: 'Remove page type',
    description: 'Accessible label of the icon button that deletes one page type of a document class, in the schema builder.',
  },
  nameLabel: {
    id: 'schemaBuilder.constraints.pageTypes.nameLabel',
    defaultMessage: 'Name',
    description: 'Label of the name field of a page type in the schema builder.',
  },
  nameHelp: {
    id: 'schemaBuilder.constraints.pageTypes.nameHelp',
    defaultMessage: "Identifier referenced by properties' Source Page Types. Must be unique within this class.",
    description:
      'Help under the Name field of a page type in the schema builder. "Source Page Types" is the label of a field of the attribute inspector; keep it worded as there.',
  },
  namePlaceholder: {
    id: 'schemaBuilder.constraints.pageTypes.namePlaceholder',
    defaultMessage: 'e.g., AccountSummary, TransactionsWorksheet',
    description: 'Example shown in the empty Name field of a page type in the schema builder. The two identifiers are samples.',
  },
  descriptionLabel: {
    id: 'schemaBuilder.constraints.pageTypes.descriptionLabel',
    defaultMessage: 'Description (Optional)',
    description: 'Label of the description field of a page type in the schema builder.',
  },
  descriptionHelp: {
    id: 'schemaBuilder.constraints.pageTypes.descriptionHelp',
    defaultMessage: 'Human-readable note describing this page sub-type.',
    description: 'Help under the Description field of a page type in the schema builder.',
  },
  descriptionPlaceholder: {
    id: 'schemaBuilder.constraints.pageTypes.descriptionPlaceholder',
    defaultMessage: 'e.g., First page with account holder + summary',
    description: 'Example shown in the empty Description field of a page type in the schema builder.',
  },
  regexLabel: {
    id: 'schemaBuilder.constraints.pageTypes.regexLabel',
    defaultMessage: 'Page Content Regex',
    description: 'Label of the field holding the regular expression that detects a page type in the text of a page, in the schema builder.',
  },
  regexHelp: {
    id: 'schemaBuilder.constraints.pageTypes.regexHelp',
    defaultMessage: 'Regex matched against per-page OCR text. First match wins. Use case-insensitive flags like (?i) when needed.',
    description:
      'Help under the Page Content Regex field of a page type in the schema builder. OCR is text recognition from images; (?i) is a regular expression flag and stays as it is.',
  },
  regexPlaceholder: {
    id: 'schemaBuilder.constraints.pageTypes.regexPlaceholder',
    defaultMessage: 'e.g., (?i)account summary',
    description:
      'Example shown in the empty Page Content Regex field of a page type in the schema builder. The regular expression stays as it is.',
  },
});

/**
 * The identifier a new page type is stored with: written into the configuration and referenced by name, so it stays
 * English. The editor shows it, so its name is not ALL-CAPS and the string-debt gate counts it.
 */
const newPageTypeNamePrefix = 'PageType';

/**
 * PageTypesEditor
 *
 * Edits the `x-aws-idp-page-types` array on a class. Each entry declares a
 * named page sub-type plus a regex used to detect the page from per-page OCR
 * text. Page-type names declared here are referenced by properties via
 * `x-aws-idp-source-page-types` to mark them as MISSING when the page is
 * absent from the section.
 */
const PageTypesEditor = ({ pageTypes = [], onChange }: PageTypesEditorProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  const handleAdd = (): void => {
    const next: PageTypeEntry = {
      id: crypto.randomUUID(),
      name: `${newPageTypeNamePrefix}${pageTypes.length + 1}`,
      description: '',
      [X_AWS_IDP_PAGE_CONTENT_REGEX]: '',
    };
    onChange([...pageTypes, next]);
    setExpanded({ ...expanded, [pageTypes.length]: true });
  };

  const handleUpdate = (index: number, field: keyof PageTypeEntry | string, value: string): void => {
    const updated = [...pageTypes];
    updated[index] = { ...updated[index], [field]: value };
    onChange(updated);
  };

  const handleDelete = (index: number): void => {
    onChange(pageTypes.filter((_, i) => i !== index));
    const next = { ...expanded };
    delete next[index];
    setExpanded(next);
  };

  const toggle = (index: number): void => {
    setExpanded({ ...expanded, [index]: !expanded[index] });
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
                <Button iconName="add-plus" onClick={handleAdd}>
                  {intl.formatMessage(messages.addPageType)}
                </Button>
              )
            }
          >
            {intl.formatMessage(messages.header, { count: pageTypes.length })}
          </Header>

          {pageTypes.length === 0 && (
            <Alert type="info" header={intl.formatMessage(messages.noneHeader)}>
              {intl.formatMessage(messages.noneBody)}
            </Alert>
          )}
        </SpaceBetween>
      </Box>

      {pageTypes.map((entry, index) => {
        const stableKey = entry.id || `page-type-${index}`;
        return (
          <ExpandableSection
            key={stableKey}
            headerText={entry.name || intl.formatMessage(messages.defaultName, { number: index + 1 })}
            expanded={expanded[index] || false}
            onChange={() => toggle(index)}
            headerActions={
              readOnly ? undefined : (
                <Button
                  iconName="remove"
                  variant="icon"
                  ariaLabel={intl.formatMessage(messages.removePageType)}
                  onClick={(e) => {
                    e.stopPropagation();
                    handleDelete(index);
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
                    value={entry.name || ''}
                    onChange={({ detail }) => handleUpdate(index, 'name', detail.value)}
                    placeholder={intl.formatMessage(messages.namePlaceholder)}
                  />
                </FormField>

                <FormField label={intl.formatMessage(messages.descriptionLabel)} description={intl.formatMessage(messages.descriptionHelp)}>
                  <Input
                    readOnly={readOnly}
                    value={entry.description || ''}
                    onChange={({ detail }) => handleUpdate(index, 'description', detail.value)}
                    placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
                  />
                </FormField>

                <FormField label={intl.formatMessage(messages.regexLabel)} description={intl.formatMessage(messages.regexHelp)}>
                  <Input
                    readOnly={readOnly}
                    value={(entry[X_AWS_IDP_PAGE_CONTENT_REGEX] as string) || ''}
                    onChange={({ detail }) => handleUpdate(index, X_AWS_IDP_PAGE_CONTENT_REGEX, detail.value)}
                    placeholder={intl.formatMessage(messages.regexPlaceholder)}
                  />
                </FormField>
              </SpaceBetween>
            </Container>
          </ExpandableSection>
        );
      })}
    </SpaceBetween>
  );
};

export default PageTypesEditor;
