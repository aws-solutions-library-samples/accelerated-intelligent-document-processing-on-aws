import React, { useState, useMemo } from 'react';
import { Box, SpaceBetween, Input, Checkbox, Button, Badge, ExpandableSection, Alert, Container } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import standardClassesCatalog from '../../data/standard-classes.json';
import { colorBackgroundItemSelected, colorBorderDividerSecondary, colorTextBodySecondary } from '@cloudscape-design/design-tokens';

const messages = defineMessages<{
  search: NoMessageValues;
  noMatch: NoMessageValues;
  duplicate: NoMessageValues;
  duplicateWarning: NoMessageValues;
  warningLabel: NoMessageValues;
  previewAttributes: NoMessageValues;
  columnAttribute: NoMessageValues;
  columnType: NoMessageValues;
  columnDescription: NoMessageValues;
  attributeCount: { readonly count: number };
  hasLists: NoMessageValues;
  hasNested: NoMessageValues;
  typeObjectRef: NoMessageValues;
  note: NoMessageValues;
  cancel: NoMessageValues;
  importSelected: { readonly count: number };
}>({
  search: {
    id: 'schemaBuilder.standardClasses.search',
    defaultMessage: 'Search standard classes...',
    description: 'Placeholder of the search box of the Import Standard Class dialog of the Document Schema builder.',
  },
  noMatch: {
    id: 'schemaBuilder.standardClasses.noMatch',
    defaultMessage: 'No standard classes match your search.',
    description: 'Shown in the Import Standard Class dialog when the search matches no standard class.',
  },
  duplicate: {
    id: 'schemaBuilder.standardClasses.duplicate',
    defaultMessage: 'Duplicate',
    description:
      'Red badge beside a standard class in the Import Standard Class dialog when a class of the same name already exists in the schema.',
  },
  duplicateWarning: {
    id: 'schemaBuilder.standardClasses.duplicateWarning',
    defaultMessage: 'A class with this name already exists. Importing will add a duplicate.',
    description:
      'Warning under a standard class in the Import Standard Class dialog when a class of the same name already exists in the schema.',
  },
  warningLabel: {
    id: 'schemaBuilder.standardClasses.warningLabel',
    defaultMessage: 'Warning',
    description: 'Screen reader label of the icon of the duplicate class warning in the Import Standard Class dialog.',
  },
  previewAttributes: {
    id: 'schemaBuilder.standardClasses.previewAttributes',
    defaultMessage: 'Preview attributes',
    description: 'Title of the expandable section that lists the attributes of a standard class in the Import Standard Class dialog.',
  },
  columnAttribute: {
    id: 'schemaBuilder.standardClasses.columnAttribute',
    defaultMessage: 'Attribute',
    description: 'Column heading of the attribute preview of a standard class: the attribute name.',
  },
  columnType: {
    id: 'schemaBuilder.standardClasses.columnType',
    defaultMessage: 'Type',
    description: 'Column heading of the attribute preview of a standard class: the type of the attribute.',
  },
  columnDescription: {
    id: 'schemaBuilder.standardClasses.columnDescription',
    defaultMessage: 'Description',
    description: 'Column heading of the attribute preview of a standard class: the description of the attribute.',
  },
  attributeCount: {
    id: 'schemaBuilder.standardClasses.attributeCount',
    defaultMessage: '{count, plural, one {# attribute} other {# attributes}}',
    description:
      'First part of the summary at the right of a standard class in the Import Standard Class dialog. {count} is how many attributes the class has.',
  },
  hasLists: {
    id: 'schemaBuilder.standardClasses.hasLists',
    defaultMessage: 'lists',
    description:
      'Part of the summary at the right of a standard class in the Import Standard Class dialog, after the attribute count: the class has list attributes. Parts are separated by a middle dot.',
  },
  hasNested: {
    id: 'schemaBuilder.standardClasses.hasNested',
    defaultMessage: 'nested',
    description:
      'Part of the summary at the right of a standard class in the Import Standard Class dialog, after the attribute count: the class has nested (object) attributes. Parts are separated by a middle dot.',
  },
  typeObjectRef: {
    id: 'schemaBuilder.standardClasses.typeObjectRef',
    defaultMessage: 'object ($ref)',
    description:
      'Type badge in the attribute preview of a standard class for an attribute that refers to another class. $ref is the JSON Schema keyword for a reference and stays as it is.',
  },
  note: {
    id: 'schemaBuilder.standardClasses.note',
    defaultMessage: 'Standard classes use AWS-optimized schemas from BDA standard blueprints. You can customize attributes after import.',
    description: 'Note under the list of the Import Standard Class dialog. BDA is Amazon Bedrock Data Automation.',
  },
  cancel: {
    id: 'schemaBuilder.standardClasses.cancel',
    defaultMessage: 'Cancel',
    description:
      'Button that closes the standard class list of the Import Standard Class dialog and goes back to the choice of how to create a class.',
  },
  importSelected: {
    id: 'schemaBuilder.standardClasses.importSelected',
    defaultMessage: 'Import Selected ({count, number})',
    description:
      'Button of the Import Standard Class dialog that adds the ticked standard classes to the schema. {count} is how many are ticked.',
  },
});

interface StandardClassEntry {
  schema: Record<string, unknown>;
  metadata: {
    source: string;
    blueprintName: string;
    description: string;
    attributeCount: number;
    hasListTypes: boolean;
    hasNestedTypes: boolean;
  };
}

interface StandardClassCatalogProps {
  onImport: (schemas: Record<string, unknown>[]) => void;
  existingClassNames: string[];
  onCancel: () => void;
}

const StandardClassCatalog: React.FC<StandardClassCatalogProps> = ({ onImport, existingClassNames, onCancel }) => {
  const intl = useIntl();
  const [searchText, setSearchText] = useState('');
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  const catalogClasses = standardClassesCatalog.classes as StandardClassEntry[];

  const filteredClasses = useMemo(() => {
    if (!searchText.trim()) return catalogClasses;
    const lower = searchText.toLowerCase();
    return catalogClasses.filter(
      (entry) =>
        (entry.schema.$id as string)?.toLowerCase().includes(lower) ||
        entry.metadata.description?.toLowerCase().includes(lower) ||
        entry.metadata.blueprintName?.toLowerCase().includes(lower),
    );
  }, [searchText, catalogClasses]);

  const toggleSelection = (id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  const handleImport = () => {
    const selectedSchemas = catalogClasses.filter((entry) => selectedIds.has(entry.schema.$id as string)).map((entry) => entry.schema);
    onImport(selectedSchemas);
  };

  const getDuplicateWarning = (classId: string): boolean => {
    return existingClassNames.some((name) => name.toLowerCase() === classId.toLowerCase());
  };

  const formatAttributeSummary = (entry: StandardClassEntry): string => {
    const parts: string[] = [];
    parts.push(intl.formatMessage(messages.attributeCount, { count: entry.metadata.attributeCount }));
    if (entry.metadata.hasListTypes) parts.push(intl.formatMessage(messages.hasLists));
    if (entry.metadata.hasNestedTypes) parts.push(intl.formatMessage(messages.hasNested));
    return parts.join(' · ');
  };

  const getPropertyNames = (schema: Record<string, unknown>): string[] => {
    const properties = schema.properties as Record<string, unknown> | undefined;
    return properties ? Object.keys(properties) : [];
  };

  const getPropertyDescription = (schema: Record<string, unknown>, propName: string): string => {
    const properties = schema.properties as Record<string, Record<string, unknown>> | undefined;
    if (!properties || !properties[propName]) return '';
    return (properties[propName].description as string) || '';
  };

  // The JSON Schema type as stored, or null for an attribute that refers to another class (it has no type of its own).
  const getPropertyType = (schema: Record<string, unknown>, propName: string): string | null => {
    const properties = schema.properties as Record<string, Record<string, unknown>> | undefined;
    if (!properties || !properties[propName]) return 'string';
    const prop = properties[propName];
    if (prop.$ref) return null;
    if (prop.type === 'array') return 'array';
    return (prop.type as string) || 'string';
  };

  return (
    <SpaceBetween size="m">
      <Input
        value={searchText}
        onChange={({ detail }) => setSearchText(detail.value)}
        placeholder={intl.formatMessage(messages.search)}
        type="search"
      />

      {filteredClasses.length === 0 && (
        <Box textAlign="center" padding="l" color="text-body-secondary">
          {intl.formatMessage(messages.noMatch)}
        </Box>
      )}

      <div
        style={{
          maxHeight: '400px',
          overflowY: 'auto',
          border: `1px solid ${colorBorderDividerSecondary}`,
          borderRadius: '8px',
        }}
      >
        <SpaceBetween size="xs">
          {filteredClasses.map((entry) => {
            const classId = entry.schema.$id as string;
            const isSelected = selectedIds.has(classId);
            const isDuplicate = getDuplicateWarning(classId);
            const propNames = getPropertyNames(entry.schema);

            return (
              <div
                key={classId}
                style={{
                  padding: '12px 16px',
                  borderBottom: `1px solid ${colorBorderDividerSecondary}`,
                  backgroundColor: isSelected ? colorBackgroundItemSelected : 'transparent',
                  cursor: 'pointer',
                  transition: 'background-color 0.15s ease',
                }}
                role="button"
                tabIndex={0}
                onClick={() => toggleSelection(classId)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    toggleSelection(classId);
                  }
                }}
              >
                <SpaceBetween size="xs">
                  <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                    <span
                      onClick={(e) => e.stopPropagation()}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.stopPropagation();
                        }
                      }}
                      role="button"
                      tabIndex={0}
                    >
                      <Checkbox checked={isSelected} onChange={() => toggleSelection(classId)} />
                    </span>
                    <Box fontWeight="bold" fontSize="body-m">
                      {classId.replace(/-/g, ' ')}
                    </Box>
                    {isDuplicate && <Badge color="red">{intl.formatMessage(messages.duplicate)}</Badge>}
                    <Box {...({ flex: '1' } as Record<string, unknown>)} />
                    <Box fontSize="body-s" color="text-body-secondary">
                      {formatAttributeSummary(entry)}
                    </Box>
                  </SpaceBetween>

                  {entry.metadata.description && (
                    <Box fontSize="body-s" color="text-body-secondary" padding={{ left: 'xl' }}>
                      {entry.metadata.description}
                    </Box>
                  )}

                  {isDuplicate && (
                    <Box padding={{ left: 'xl' }}>
                      <Alert type="warning" statusIconAriaLabel={intl.formatMessage(messages.warningLabel)}>
                        {intl.formatMessage(messages.duplicateWarning)}
                      </Alert>
                    </Box>
                  )}

                  <div
                    onClick={(e) => e.stopPropagation()}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.stopPropagation();
                      }
                    }}
                    role="button"
                    tabIndex={0}
                    style={{ paddingLeft: '20px' }}
                  >
                    <ExpandableSection headerText={intl.formatMessage(messages.previewAttributes)} variant="footer">
                      <Container disableContentPaddings>
                        <div style={{ maxHeight: '200px', overflowY: 'auto' }}>
                          <table
                            style={{
                              width: '100%',
                              borderCollapse: 'collapse',
                              fontSize: '13px',
                            }}
                          >
                            <thead>
                              <tr style={{ borderBottom: `1px solid ${colorBorderDividerSecondary}` }}>
                                <th style={{ textAlign: 'left', padding: '6px 8px', fontWeight: 600 }}>
                                  {intl.formatMessage(messages.columnAttribute)}
                                </th>
                                <th style={{ textAlign: 'left', padding: '6px 8px', fontWeight: 600 }}>
                                  {intl.formatMessage(messages.columnType)}
                                </th>
                                <th style={{ textAlign: 'left', padding: '6px 8px', fontWeight: 600 }}>
                                  {intl.formatMessage(messages.columnDescription)}
                                </th>
                              </tr>
                            </thead>
                            <tbody>
                              {propNames.map((propName) => (
                                <tr key={propName} style={{ borderBottom: `1px solid ${colorBorderDividerSecondary}` }}>
                                  <td style={{ padding: '4px 8px', fontFamily: 'monospace' }}>{propName}</td>
                                  <td style={{ padding: '4px 8px' }}>
                                    <Badge color={getPropertyType(entry.schema, propName) === 'array' ? 'grey' : 'blue'}>
                                      {getPropertyType(entry.schema, propName) ?? intl.formatMessage(messages.typeObjectRef)}
                                    </Badge>
                                  </td>
                                  <td style={{ padding: '4px 8px', color: colorTextBodySecondary }}>
                                    {getPropertyDescription(entry.schema, propName)}
                                  </td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      </Container>
                    </ExpandableSection>
                  </div>
                </SpaceBetween>
              </div>
            );
          })}
        </SpaceBetween>
      </div>

      <Box fontSize="body-s" color="text-body-secondary">
        <SpaceBetween direction="horizontal" size="xs" alignItems="center">
          <span>ℹ️</span>
          <span>{intl.formatMessage(messages.note)}</span>
        </SpaceBetween>
      </Box>

      <Box float="right">
        <SpaceBetween direction="horizontal" size="xs">
          <Button variant="link" onClick={onCancel}>
            {intl.formatMessage(messages.cancel)}
          </Button>
          <Button variant="primary" onClick={handleImport} disabled={selectedIds.size === 0}>
            {intl.formatMessage(messages.importSelected, { count: selectedIds.size })}
          </Button>
        </SpaceBetween>
      </Box>
    </SpaceBetween>
  );
};

export default StandardClassCatalog;
