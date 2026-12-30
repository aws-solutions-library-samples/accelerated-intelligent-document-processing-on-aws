import React, { useState, useMemo } from 'react';
import { Box, Tabs, SpaceBetween, Alert, Container, Header } from '@cloudscape-design/components';
import Editor from '@monaco-editor/react';
import { FormattedMessage, defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { X_AWS_IDP_DOCUMENT_TYPE } from '../../constants/schemaConstants';
import SchemaDiagram from './SchemaDiagram';
import { resolveAttributeType } from './utils/schemaHelpers';

const messages = defineMessages<{
  totalAttributes: { readonly count: number; readonly strong: MessageTag };
  requiredAttributes: { readonly count: number; readonly strong: MessageTag };
  optionalAttributes: { readonly count: number; readonly strong: MessageTag };
  typeString: { readonly count: number; readonly strong: MessageTag };
  typeNumber: { readonly count: number; readonly strong: MessageTag };
  typeBoolean: { readonly count: number; readonly strong: MessageTag };
  typeObject: { readonly count: number; readonly strong: MessageTag };
  typeArray: { readonly count: number; readonly strong: MessageTag };
  withConstraints: { readonly count: number; readonly strong: MessageTag };
  withComposition: { readonly count: number; readonly strong: MessageTag };
  withConditionals: { readonly count: number; readonly strong: MessageTag };
  overviewHeader: NoMessageValues;
  typeHeader: NoMessageValues;
  advancedHeader: NoMessageValues;
  jsonSchemaTab: NoMessageValues;
  editorLoading: NoMessageValues;
  draftNote: NoMessageValues;
  diagramTab: NoMessageValues;
  statsTab: NoMessageValues;
  schemaTabLabel: { readonly number: number };
  schemaForType: { readonly name: string };
  includesDefs: { readonly count: number };
  statsNote: { readonly name: string };
}>({
  totalAttributes: {
    id: 'schemaBuilder.preview.totalAttributes',
    defaultMessage: 'Total Attributes: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Attribute Overview: how many attributes the selected class has. {count} is that number, shown in bold.',
  },
  requiredAttributes: {
    id: 'schemaBuilder.preview.requiredAttributes',
    defaultMessage: 'Required Attributes: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Attribute Overview: how many of the attributes of the selected class are required. {count} is that number, shown in bold.',
  },
  optionalAttributes: {
    id: 'schemaBuilder.preview.optionalAttributes',
    defaultMessage: 'Optional Attributes: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Attribute Overview: how many of the attributes of the selected class are optional. {count} is that number, shown in bold.',
  },
  typeString: {
    id: 'schemaBuilder.preview.typeString',
    defaultMessage: 'String: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Type Distribution: how many attributes of the selected class are of type string. {count} is that number, shown in bold.',
  },
  typeNumber: {
    id: 'schemaBuilder.preview.typeNumber',
    defaultMessage: 'Number/Integer: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Type Distribution: how many attributes of the selected class are numbers (number or integer). {count} is that number, shown in bold.',
  },
  typeBoolean: {
    id: 'schemaBuilder.preview.typeBoolean',
    defaultMessage: 'Boolean: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Type Distribution: how many attributes of the selected class are of type boolean. {count} is that number, shown in bold.',
  },
  typeObject: {
    id: 'schemaBuilder.preview.typeObject',
    defaultMessage: 'Object: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Type Distribution: how many attributes of the selected class are objects. {count} is that number, shown in bold.',
  },
  typeArray: {
    id: 'schemaBuilder.preview.typeArray',
    defaultMessage: 'Array: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Type Distribution: how many attributes of the selected class are lists (arrays). {count} is that number, shown in bold.',
  },
  withConstraints: {
    id: 'schemaBuilder.preview.withConstraints',
    defaultMessage: 'Attributes with Constraints: <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Advanced Features: how many attributes of the selected class have constraints such as a pattern, a length or a range. {count} is that number, shown in bold.',
  },
  withComposition: {
    id: 'schemaBuilder.preview.withComposition',
    defaultMessage: 'Attributes with Composition (oneOf/anyOf/allOf): <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Advanced Features: how many attributes of the selected class use a composition keyword. oneOf, anyOf and allOf are JSON Schema keywords and stay as they are. {count} is the number, shown in bold.',
  },
  withConditionals: {
    id: 'schemaBuilder.preview.withConditionals',
    defaultMessage: 'Attributes with Conditionals (if/then/else): <strong>{count, number}</strong>',
    description:
      'Line of the Statistics tab of the schema builder preview, under Advanced Features: how many attributes of the selected class have a condition. if, then and else are JSON Schema keywords and stay as they are. {count} is the number, shown in bold.',
  },
  overviewHeader: {
    id: 'schemaBuilder.preview.overviewHeader',
    defaultMessage: 'Attribute Overview',
    description: 'Heading of the first box of the Statistics tab of the schema builder preview.',
  },
  typeHeader: {
    id: 'schemaBuilder.preview.typeHeader',
    defaultMessage: 'Type Distribution',
    description:
      'Heading of the second box of the Statistics tab of the schema builder preview: how many attributes there are of each type.',
  },
  advancedHeader: {
    id: 'schemaBuilder.preview.advancedHeader',
    defaultMessage: 'Advanced Features',
    description:
      'Heading of the third box of the Statistics tab of the schema builder preview: how many attributes use constraints, composition or conditions.',
  },
  jsonSchemaTab: {
    id: 'schemaBuilder.preview.jsonSchemaTab',
    defaultMessage: 'JSON Schema',
    description: 'Label of the tab of the schema builder preview that shows the exported JSON Schema, when there is one schema.',
  },
  editorLoading: {
    id: 'schemaBuilder.preview.editorLoading',
    defaultMessage: 'Loading...',
    description: 'Schema builder preview, JSON Schema tab: shown in place of the JSON editor while the editor loads.',
  },
  draftNote: {
    id: 'schemaBuilder.preview.draftNote',
    defaultMessage: 'JSON Schema draft 2020-12 representation',
    description: 'Notice above the exported JSON Schema in the schema builder preview, when there is one schema.',
  },
  diagramTab: {
    id: 'schemaBuilder.preview.diagramTab',
    defaultMessage: 'Diagram',
    description: 'Label of the tab of the schema builder preview that shows the entity-relationship diagram of the classes.',
  },
  statsTab: {
    id: 'schemaBuilder.preview.statsTab',
    defaultMessage: 'Statistics',
    description: 'Label of the tab of the schema builder preview that shows statistics of the selected class.',
  },
  schemaTabLabel: {
    id: 'schemaBuilder.preview.schemaTabLabel',
    defaultMessage: 'Schema {number, number}',
    description:
      'Label of a tab of the schema builder preview that shows the exported JSON Schema of one document type, used when the schema has no document type name or id. {number} is the position of the schema, counted from 1.',
  },
  schemaForType: {
    id: 'schemaBuilder.preview.schemaForType',
    defaultMessage: 'JSON Schema for document type: {name}',
    description:
      'Notice above the exported JSON Schema of one document type in the schema builder preview, when there are several schemas. {name} is the document type name or schema id, shown as stored.',
  },
  includesDefs: {
    id: 'schemaBuilder.preview.includesDefs',
    defaultMessage:
      '{count, plural, one {This schema includes # referenced class in $defs} other {This schema includes # referenced classes in $defs}}',
    description:
      'Notice above the exported JSON Schema in the schema builder preview. {count} is how many classes it carries in its $defs, the JSON Schema keyword for definitions, which stays as it is.',
  },
  statsNote: {
    id: 'schemaBuilder.preview.statsNote',
    defaultMessage: 'Schema complexity and feature usage statistics (selected class: {name})',
    description:
      'Notice at the top of the Statistics tab of the schema builder preview. {name} is the name of the selected class, shown as stored.',
  },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface SchemaClass {
  id: string;
  name: string;
  attributes?: {
    properties?: Record<string, SchemaAttribute>;
    required?: string[];
  };
  [key: string]: unknown;
}

interface SchemaAttribute {
  type?: string;
  pattern?: string;
  format?: string;
  minLength?: number;
  maxLength?: number;
  minimum?: number;
  maximum?: number;
  enum?: unknown[];
  const?: unknown;
  oneOf?: unknown[];
  anyOf?: unknown[];
  allOf?: unknown[];
  not?: unknown;
  if?: unknown;
  [key: string]: unknown;
}

interface SchemaStats {
  totalAttributes: number;
  requiredAttributes: number;
  stringAttributes: number;
  numberAttributes: number;
  booleanAttributes: number;
  objectAttributes: number;
  arrayAttributes: number;
  withConstraints: number;
  withComposition: number;
  withConditional: number;
}

interface ExportedSchema {
  $id?: string;
  $defs?: Record<string, unknown>;
  [key: string]: unknown;
}

interface SchemaPreviewTabsProps {
  classes: SchemaClass[];
  selectedClassId?: string | null;
  exportedSchemas?: ExportedSchema | ExportedSchema[] | null;
  onSelectClass?: ((classId: string) => void) | null;
}

/**
 * `allClasses` is threaded in only so a property declared as a bare
 * `{"$ref": "#/$defs/Address"}` — which carries no `type` of its own — is counted
 * in the Type Distribution instead of falling through every branch and appearing
 * in no bucket at all, leaving the buckets short of `totalAttributes`
 * (GitHub #906).
 */
const getSchemaStats = (schema: SchemaClass | undefined, allClasses: SchemaClass[] = []): SchemaStats => {
  if (!schema) return {} as SchemaStats;

  const props = schema.attributes?.properties || {};
  const stats: SchemaStats = {
    totalAttributes: Object.keys(props).length,
    requiredAttributes: (schema.attributes?.required || []).length,
    stringAttributes: 0,
    numberAttributes: 0,
    booleanAttributes: 0,
    objectAttributes: 0,
    arrayAttributes: 0,
    withConstraints: 0,
    withComposition: 0,
    withConditional: 0,
  };

  Object.values(props).forEach((attr) => {
    const attrType = resolveAttributeType(attr, allClasses);
    if (attrType === 'string') {
      stats.stringAttributes += 1;
    } else if (attrType === 'number' || attrType === 'integer') {
      stats.numberAttributes += 1;
    } else if (attrType === 'boolean') {
      stats.booleanAttributes += 1;
    } else if (attrType === 'object') {
      stats.objectAttributes += 1;
    } else if (attrType === 'array') {
      stats.arrayAttributes += 1;
    }

    if (attr.pattern || attr.format || attr.minLength || attr.maxLength || attr.minimum || attr.maximum || attr.enum || attr.const) {
      stats.withConstraints += 1;
    }

    if (attr.oneOf || attr.anyOf || attr.allOf || attr.not) {
      stats.withComposition += 1;
    }

    if (attr.if) {
      stats.withConditional += 1;
    }
  });

  return stats;
};

interface SchemaStatsContentProps {
  stats: SchemaStats;
}

const SchemaStatsContent = ({ stats }: SchemaStatsContentProps): React.JSX.Element => {
  const intl = useIntl();
  const line = (message: typeof messages.totalAttributes, count: number) => (
    <Box>
      <FormattedMessage {...message} values={{ count, strong: bold }} />
    </Box>
  );
  return (
    <Box>
      <SpaceBetween size="m">
        <Container header={<Header variant="h3">{intl.formatMessage(messages.overviewHeader)}</Header>}>
          <SpaceBetween size="s">
            {line(messages.totalAttributes, stats.totalAttributes)}
            {line(messages.requiredAttributes, stats.requiredAttributes)}
            {line(messages.optionalAttributes, stats.totalAttributes - stats.requiredAttributes)}
          </SpaceBetween>
        </Container>

        <Container header={<Header variant="h3">{intl.formatMessage(messages.typeHeader)}</Header>}>
          <SpaceBetween size="s">
            {line(messages.typeString, stats.stringAttributes)}
            {line(messages.typeNumber, stats.numberAttributes)}
            {line(messages.typeBoolean, stats.booleanAttributes)}
            {line(messages.typeObject, stats.objectAttributes)}
            {line(messages.typeArray, stats.arrayAttributes)}
          </SpaceBetween>
        </Container>

        <Container header={<Header variant="h3">{intl.formatMessage(messages.advancedHeader)}</Header>}>
          <SpaceBetween size="s">
            {line(messages.withConstraints, stats.withConstraints)}
            {line(messages.withComposition, stats.withComposition)}
            {line(messages.withConditionals, stats.withConditional)}
          </SpaceBetween>
        </Container>
      </SpaceBetween>
    </Box>
  );
};

const SchemaPreviewTabs = ({
  classes,
  selectedClassId = null,
  exportedSchemas = null,
  onSelectClass = null,
}: SchemaPreviewTabsProps): React.JSX.Element => {
  const intl = useIntl();
  const [activeTabId, setActiveTabId] = useState('diagram');

  // Memoize selected class with shallow comparison
  const selectedClass = useMemo(() => {
    return classes.find((cls) => cls.id === selectedClassId);
  }, [classes, selectedClassId]);

  // Determine if we have multiple schemas
  const schemas = useMemo(() => {
    if (!exportedSchemas) return [];
    const schemaArray = Array.isArray(exportedSchemas) ? exportedSchemas : [exportedSchemas];
    return schemaArray;
  }, [exportedSchemas]);

  // Generate tabs for each document type schema
  const schemaTabs = useMemo(() => {
    return schemas.map((schema, index) => ({
      id: `schema-${index}`,
      label:
        schemas.length > 1
          ? `${(schema as Record<string, unknown>)[X_AWS_IDP_DOCUMENT_TYPE] || schema.$id || intl.formatMessage(messages.schemaTabLabel, { number: index + 1 })}`
          : intl.formatMessage(messages.jsonSchemaTab),
      content: (
        <SpaceBetween size="m">
          <Alert type="info">
            {schemas.length > 1
              ? intl.formatMessage(messages.schemaForType, {
                  name: String((schema as Record<string, unknown>)[X_AWS_IDP_DOCUMENT_TYPE] || schema.$id),
                })
              : intl.formatMessage(messages.draftNote)}
            <br />
            {schema.$defs && Object.keys(schema.$defs).length > 0 && (
              <>{intl.formatMessage(messages.includesDefs, { count: Object.keys(schema.$defs).length })}</>
            )}
          </Alert>
          <Editor
            height="calc(100vh - 400px)"
            defaultLanguage="json"
            loading={intl.formatMessage(messages.editorLoading)}
            value={JSON.stringify(schema, null, 2)}
            options={{
              readOnly: true,
              minimap: { enabled: false },
              lineNumbers: 'on',
              scrollBeyondLastLine: false,
              wordWrap: 'on',
            }}
            theme="vs"
          />
        </SpaceBetween>
      ),
    }));
  }, [schemas, intl]);

  // The diagram is always available (it renders from `classes`); the JSON Schema
  // tabs only appear once there are exportable document-type schemas.
  const diagramTab = {
    id: 'diagram',
    label: intl.formatMessage(messages.diagramTab),
    content: <SchemaDiagram classes={classes} selectedClassId={selectedClassId} onSelectClass={onSelectClass} />,
  };

  // Combine all tabs: Diagram first, then per-document-type JSON Schema, then Statistics.
  const allTabs = [
    diagramTab,
    ...schemaTabs,
    ...(selectedClass
      ? [
          {
            id: 'stats',
            label: intl.formatMessage(messages.statsTab),
            content: (
              <SpaceBetween size="m">
                <Alert type="info">{intl.formatMessage(messages.statsNote, { name: selectedClass.name })}</Alert>
                <SchemaStatsContent stats={getSchemaStats(selectedClass, classes)} />
              </SpaceBetween>
            ),
          },
        ]
      : []),
  ];

  return (
    <Box>
      <Tabs activeTabId={activeTabId} onChange={({ detail }) => setActiveTabId(detail.activeTabId)} tabs={allTabs} />
    </Box>
  );
};

// Memoize the component to prevent re-renders when props haven't changed
export default React.memo(SchemaPreviewTabs);
