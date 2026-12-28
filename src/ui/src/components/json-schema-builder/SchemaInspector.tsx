import React, { useState, useEffect } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  FormField,
  Header,
  Input,
  Multiselect,
  RadioGroup,
  Select,
  SpaceBetween,
  Spinner,
  StatusIndicator,
  Textarea,
} from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import useUserRole from '../../hooks/use-user-role';
import { describeApiError, describeServerText } from '../../hooks/utils/graphql-error';
import StringConstraints from './constraints/StringConstraints';
import NumberConstraints from './constraints/NumberConstraints';
import ArrayConstraints from './constraints/ArrayConstraints';
import RowKeyField, { storedRowKey } from './constraints/RowKeyField';
import ObjectConstraints from './constraints/ObjectConstraints';
import MetadataFields from './constraints/MetadataFields';
import ValueConstraints from './constraints/ValueConstraints';
import ExamplesEditor from './constraints/ExamplesEditor';
import PolicyUploadHistory from './PolicyUploadHistory';
import { reviewedMark, specificityFlag, specificityMessages, type PolicyRuleFinding } from './utils/specificity';
import PageTypesEditor, { PageTypeEntry } from './constraints/PageTypesEditor';
import {
  localizeOptions,
  MODEL_OVERRIDE_DEFAULT_LABEL,
  TYPE_OPTIONS,
  TYPE_STRING,
  EVALUATION_THRESHOLD_DEFAULTS,
  EVALUATION_MATCH_THRESHOLD_DEFAULTS,
  METHODS_REQUIRING_THRESHOLD,
  METHODS_REQUIRING_MATCH_THRESHOLD,
  EVALUATION_METHOD_HUNGARIAN,
  X_AWS_IDP_DOCUMENT_TYPE,
  X_AWS_IDP_EVALUATION_METHOD,
  X_AWS_IDP_EVALUATION_THRESHOLD,
  X_AWS_IDP_EVALUATION_WEIGHT,
  X_AWS_IDP_EVALUATION_MATCH_THRESHOLD,
  X_AWS_IDP_CONFIDENCE_THRESHOLD,
  X_AWS_IDP_EXAMPLES,
  X_AWS_IDP_DOCUMENT_NAME_REGEX,
  X_AWS_IDP_POLICY_UPLOADS,
  X_AWS_IDP_SPECIFICITY_REVIEWED,
  X_AWS_IDP_PAGE_CONTENT_REGEX,
  X_AWS_IDP_EXTRACTION_MODEL,
  X_AWS_IDP_EXTRACTION_ESCALATION_MODEL,
  X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT,
  X_AWS_IDP_EXTRACTION_TASK_PROMPT,
  EXTRACTION_MODEL_OVERRIDE_OPTIONS,
  X_AWS_IDP_EXCLUDE_FROM_PROCESSING,
  X_AWS_IDP_EXCLUSION_REASON,
  X_AWS_IDP_DECISION_MODEL_DESCRIPTION,
  X_AWS_IDP_INSTANCE_ARRAY,
  X_AWS_IDP_MULTI_INSTANCE,
  X_AWS_IDP_PAGE_TYPES,
  X_AWS_IDP_SOURCE_PAGE_TYPES,
  X_AWS_IDP_VALIDATION_ENGINE,
  X_AWS_IDP_RULE_ID,
  X_AWS_IDP_RULE_JSON,
  X_AWS_IDP_ROW_KEY,
  VALIDATION_ENGINE_OPTIONS,
} from '../../constants/schemaConstants';
import { designationProblem, unresolvedRefs } from '../../utils/idpSchemaExtensions';
import { HOOK_ONLY_POLICY, isHookableSchemaKey } from '../../utils/hook-only-policy';
import { useEditedProfileHookOnly } from '../../contexts/hook-only-profile';
import { hookOnlyFieldMessages } from '../common/hook-only-messages';
import { availableEvaluationMethods, isStructuredArrayAttribute } from './utils/evaluationMethods';
import { refAttributeUpdates, refNode } from './utils/schemaHelpers';
import { useSchemaBuilderReadOnly } from '../../contexts/schema-builder-read-only';

interface SchemaAttribute {
  type?: string;
  $ref?: string;
  description?: string;
  properties?: Record<string, unknown>;
  required?: string[];
  minProperties?: number;
  maxProperties?: number;
  additionalProperties?: boolean | Record<string, unknown>;
  items?: {
    type?: string;
    $ref?: string;
    properties?: Record<string, unknown>;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

/**
 * A few-shot example entry. Field keys are the canonical `x-aws-idp-*` names
 * (legacy camelCase keys are still read) — see ExamplesEditor.
 */
type Example = Record<string, unknown>;

interface SchemaClass {
  id: string;
  name: string;
  description?: string;
  attributes?: {
    properties?: Record<string, SchemaAttribute>;
    required?: string[];
  };
  [key: string]: unknown;
}

interface UsageInfo {
  className: string;
  classId: string;
  attributeName: string;
  type: string;
}

interface SchemaInspectorProps {
  selectedClass?: SchemaClass | null;
  selectedAttribute?: SchemaAttribute | null;
  selectedAttributeName?: string | null;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
  onUpdateClass?: (updates: Record<string, unknown>) => void;
  onRenameAttribute?: (newName: string) => boolean;
  availableClasses?: SchemaClass[];
  isRequired?: boolean;
  onToggleRequired?: (checked: boolean) => void;
  onNavigateToClass?: ((classId: string) => void) | null;
  onNavigateToAttribute?: ((classId: string, attributeName: string | null) => void) | null;
  isRuleSchema?: boolean;
  /** The server's finding that the selected rule may hold values from one document. */
  specificityFinding?: PolicyRuleFinding | null;
}

// GraphQL mutation for generating RuleJSON
const GENERATE_RULE_JSON_MUTATION = /* GraphQL */ `
  mutation GenerateRuleJson($ruleDescription: String!) {
    generateRuleJson(ruleDescription: $ruleDescription) {
      success
      ruleJson
      error {
        type
        message
      }
    }
  }
`;

const ruleJsonMessages = defineMessages<{ generateAction: NoMessageValues; notConfigured: NoMessageValues }>({
  generateAction: {
    id: 'schemaBuilder.ruleJson.generateAction',
    defaultMessage: 'generate RuleJSON',
    description:
      'Infinitive verb phrase completing "Failed to …" or "You do not have permission to …", when generating the RuleJSON (SMT-LIB constraints for the Z3 solver) of a policy rule failed. RuleJSON is a product term.',
  },
  notConfigured: {
    id: 'schemaBuilder.ruleJson.notConfigured',
    defaultMessage: 'No RuleJSON is configured for this rule.',
    description:
      'Shown in place of the Generate RuleJSON button to a user whose role cannot generate it, when the Z3 policy rule has no RuleJSON yet. RuleJSON is a product term.',
  },
});

const ruleJsonSectionMessages = defineMessages<{
  descriptionRequired: NoMessageValues;
  generateFailed: NoMessageValues;
  invalidJson: NoMessageValues;
  fieldLabel: NoMessageValues;
  fieldDescription: NoMessageValues;
  configured: NoMessageValues;
  regenerate: NoMessageValues;
  edit: NoMessageValues;
  remove: NoMessageValues;
  save: NoMessageValues;
  cancel: NoMessageValues;
  generate: NoMessageValues;
  generateTooltip: NoMessageValues;
  translating: NoMessageValues;
}>({
  descriptionRequired: {
    id: 'schemaBuilder.ruleJson.descriptionRequired',
    defaultMessage: 'Rule description is required. Add a description first.',
    description:
      'Error shown under the RuleJSON field of a policy rule in the schema builder when Generate RuleJSON is clicked while the rule has no description. RuleJSON is a product term.',
  },
  generateFailed: {
    id: 'schemaBuilder.ruleJson.generateFailed',
    defaultMessage: 'Failed to generate RuleJSON',
    description:
      'Error shown in the RuleJSON section of a policy rule in the schema builder when generating RuleJSON failed and the server gave no reason. RuleJSON is a product term.',
  },
  invalidJson: {
    id: 'schemaBuilder.ruleJson.invalidJson',
    defaultMessage: 'Invalid JSON. Please fix syntax errors before saving.',
    description:
      'Error shown under the RuleJSON editor of a policy rule in the schema builder when the edited text is not valid JSON and Save was clicked.',
  },
  fieldLabel: {
    id: 'schemaBuilder.ruleJson.fieldLabel',
    defaultMessage: 'RuleJSON (Symbolic Z3)',
    description:
      'Label of the RuleJSON section of a policy rule that uses the Symbolic (Z3) validation engine, in the schema builder. RuleJSON and Z3 are product terms.',
  },
  fieldDescription: {
    id: 'schemaBuilder.ruleJson.fieldDescription',
    defaultMessage: 'SMT-LIB constraints generated from the rule description. Required for Z3 validation.',
    description:
      'Help under the RuleJSON section label of a policy rule in the schema builder. SMT-LIB is the name of a constraint language and Z3 the name of the solver.',
  },
  configured: {
    id: 'schemaBuilder.ruleJson.configured',
    defaultMessage: 'RuleJSON configured',
    description:
      'Status shown in the RuleJSON section of a policy rule in the schema builder when the rule already has RuleJSON. RuleJSON is a product term.',
  },
  regenerate: {
    id: 'schemaBuilder.ruleJson.regenerate',
    defaultMessage: 'Regenerate',
    description:
      'Button in the RuleJSON section of a policy rule in the schema builder that generates the RuleJSON again from the rule description.',
  },
  edit: {
    id: 'schemaBuilder.ruleJson.edit',
    defaultMessage: 'Edit',
    description: 'Button in the RuleJSON section of a policy rule in the schema builder that opens the RuleJSON text for editing.',
  },
  remove: {
    id: 'schemaBuilder.ruleJson.remove',
    defaultMessage: 'Remove',
    description: "Link button in the RuleJSON section of a policy rule in the schema builder that deletes the rule's RuleJSON.",
  },
  save: {
    id: 'schemaBuilder.ruleJson.save',
    defaultMessage: 'Save',
    description: 'Button under the RuleJSON editor of a policy rule in the schema builder that keeps the edited RuleJSON.',
  },
  cancel: {
    id: 'schemaBuilder.ruleJson.cancel',
    defaultMessage: 'Cancel',
    description: 'Button under the RuleJSON editor of a policy rule in the schema builder that closes the editor without keeping the edit.',
  },
  generate: {
    id: 'schemaBuilder.ruleJson.generate',
    defaultMessage: 'Generate RuleJSON',
    description:
      "Button in the RuleJSON section of a policy rule in the schema builder that has the service write the rule's RuleJSON from its description. RuleJSON is a product term.",
  },
  generateTooltip: {
    id: 'schemaBuilder.ruleJson.generateTooltip',
    defaultMessage:
      'Translates the natural language rule description into formal SMT-LIB constraints that the Z3 solver uses for deterministic validation',
    description:
      'Tooltip of the Generate RuleJSON button of a policy rule in the schema builder. SMT-LIB is the name of a constraint language and Z3 the name of the solver.',
  },
  translating: {
    id: 'schemaBuilder.ruleJson.translating',
    defaultMessage: 'Translating rule to SMT-LIB constraints...',
    description:
      'Progress text beside a spinner in the RuleJSON section of a policy rule in the schema builder while RuleJSON is being generated. SMT-LIB is the name of a constraint language.',
  },
});

type GenerateError =
  | { kind: 'descriptionRequired' | 'generateFailed' | 'invalidJson' }
  | { kind: 'server'; text: string }
  | { kind: 'api'; error: unknown };

/**
 * Sub-component for Z3 RuleJSON generation and display.
 * Shows Generate button + JSON viewer/editor when engine is Z3. Generate and
 * Regenerate call generateRuleJson, so they are offered only to a role it admits.
 */
const RuleJsonSection: React.FC<{
  selectedAttribute: SchemaAttribute;
  onUpdate: (updates: Partial<SchemaAttribute>) => void;
}> = ({ selectedAttribute, onUpdate }) => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  // generateRuleJson is Admin or Author, as the API admits it.
  const { canWrite } = useUserRole();
  const [isGenerating, setIsGenerating] = useState(false);
  // What went wrong, not its words: the text is formatted when shown, so a language switch changes it.
  const [generateError, setGenerateError] = useState<GenerateError | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [editValue, setEditValue] = useState('');

  const existingRuleJson = selectedAttribute[X_AWS_IDP_RULE_JSON] as Record<string, unknown> | undefined;
  const ruleDescription = (selectedAttribute.description as string) || '';

  const generateErrorText = (error: GenerateError): string => {
    switch (error.kind) {
      case 'server':
        return describeServerText(error.text, intl);
      case 'api':
        return describeApiError(error.error, ruleJsonMessages.generateAction, intl);
      default:
        return intl.formatMessage(ruleJsonSectionMessages[error.kind]);
    }
  };

  const handleGenerate = async () => {
    if (!ruleDescription.trim()) {
      setGenerateError({ kind: 'descriptionRequired' });
      return;
    }
    setIsGenerating(true);
    setGenerateError(null);
    try {
      const client = generateClient();
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      const result: any = await client.graphql({
        query: GENERATE_RULE_JSON_MUTATION,
        variables: { ruleDescription: ruleDescription.trim() },
      });
      const response = result.data?.generateRuleJson;
      if (response?.success && response.ruleJson) {
        const parsed = JSON.parse(response.ruleJson);
        onUpdate({ [X_AWS_IDP_RULE_JSON]: parsed });
        setGenerateError(null);
      } else {
        setGenerateError(response?.error?.message ? { kind: 'server', text: response.error.message } : { kind: 'generateFailed' });
      }
    } catch (err: unknown) {
      setGenerateError({ kind: 'api', error: err });
    } finally {
      setIsGenerating(false);
    }
  };

  const handleSaveEdit = () => {
    try {
      const parsed = JSON.parse(editValue);
      onUpdate({ [X_AWS_IDP_RULE_JSON]: parsed });
      setIsEditing(false);
      setGenerateError(null);
    } catch {
      setGenerateError({ kind: 'invalidJson' });
    }
  };

  return (
    <SpaceBetween size="s">
      <FormField
        label={intl.formatMessage(ruleJsonSectionMessages.fieldLabel)}
        description={intl.formatMessage(ruleJsonSectionMessages.fieldDescription)}
      >
        {existingRuleJson ? (
          <SpaceBetween size="xs">
            <StatusIndicator type="success">{intl.formatMessage(ruleJsonSectionMessages.configured)}</StatusIndicator>
            {readOnly ? null : !isEditing ? (
              <SpaceBetween size="xs" direction="horizontal">
                {canWrite && (
                  <Button onClick={handleGenerate} loading={isGenerating} iconName="refresh">
                    {intl.formatMessage(ruleJsonSectionMessages.regenerate)}
                  </Button>
                )}
                <Button
                  onClick={() => {
                    setEditValue(JSON.stringify(existingRuleJson, null, 2));
                    setIsEditing(true);
                  }}
                  iconName="edit"
                >
                  {intl.formatMessage(ruleJsonSectionMessages.edit)}
                </Button>
                <Button onClick={() => onUpdate({ [X_AWS_IDP_RULE_JSON]: undefined })} variant="link">
                  {intl.formatMessage(ruleJsonSectionMessages.remove)}
                </Button>
              </SpaceBetween>
            ) : (
              <SpaceBetween size="xs">
                <Textarea readOnly={readOnly} value={editValue} onChange={({ detail }) => setEditValue(detail.value)} rows={12} />
                <SpaceBetween size="xs" direction="horizontal">
                  <Button onClick={handleSaveEdit} variant="primary">
                    {intl.formatMessage(ruleJsonSectionMessages.save)}
                  </Button>
                  <Button onClick={() => setIsEditing(false)}>{intl.formatMessage(ruleJsonSectionMessages.cancel)}</Button>
                </SpaceBetween>
              </SpaceBetween>
            )}
            {(readOnly || !isEditing) && <Textarea value={JSON.stringify(existingRuleJson, null, 2)} readOnly rows={8} />}
          </SpaceBetween>
        ) : !canWrite || readOnly ? (
          <Box color="text-status-inactive">{intl.formatMessage(ruleJsonMessages.notConfigured)}</Box>
        ) : (
          <SpaceBetween size="xs">
            <div title={intl.formatMessage(ruleJsonSectionMessages.generateTooltip)}>
              <Button onClick={handleGenerate} loading={isGenerating} variant="primary" iconName="gen-ai">
                {intl.formatMessage(ruleJsonSectionMessages.generate)}
              </Button>
            </div>
            {isGenerating && (
              <Box>
                <Spinner /> {intl.formatMessage(ruleJsonSectionMessages.translating)}
              </Box>
            )}
          </SpaceBetween>
        )}
      </FormField>
      {generateError && <Alert type="error">{generateErrorText(generateError)}</Alert>}
    </SpaceBetween>
  );
};

/**
 * Names of the class's own top-level properties that are an ARRAY OF OBJECTS.
 *
 * These are the only legal values for `x-aws-idp-instance-array` (Designate
 * mode): the backend config validator
 * (`IDPConfig.validate_instance_array` in `config/models.py`) hard-rejects a
 * name that is not a top-level array-of-object, so offering a free-text box
 * here would let a user save a config the pipeline then refuses to load.
 * A `$ref`'d `items` counts — that is the idiom this editor itself emits for a
 * reusable record type, and the validator resolves it.
 */
const arrayOfObjectPropertyNames = (cls: SchemaClass): string[] => {
  const properties = cls.attributes?.properties || {};
  return Object.entries(properties)
    .filter(([, spec]) => {
      if (!spec || spec.type !== 'array') return false;
      const items = spec.items;
      if (!items) return false;
      return Boolean(items.$ref) || items.type === 'object' || Boolean(items.properties);
    })
    .map(([name]) => name);
};

const multiInstanceMessages = defineMessages<{
  label: NoMessageValues;
  description: NoMessageValues;
  oneLabel: NoMessageValues;
  oneDescription: NoMessageValues;
  designateLabel: NoMessageValues;
  designateUnavailable: NoMessageValues;
  designateAvailable: NoMessageValues;
  synthesizeLabel: NoMessageValues;
  synthesizeDescription: NoMessageValues;
  recordArrayLabel: NoMessageValues;
  recordArrayDescription: NoMessageValues;
  recordArrayRequired: NoMessageValues;
  recordArrayPlaceholder: NoMessageValues;
  notArrayOfObjects: { readonly name: string };
  resultingShape: NoMessageValues;
  shape: { readonly className: string; readonly fields: string };
  shapeDocument: NoMessageValues;
  shapeFields: NoMessageValues;
  collides: { readonly strong: MessageTag };
  wrapper: { readonly arrayName: string; readonly strong: MessageTag };
  single: NoMessageValues;
}>({
  label: {
    id: 'schemaBuilder.multiInstance.label',
    defaultMessage: 'Records per section',
    description: 'Label of the choice, on a document class in the schema builder, of how many records of the class one section can hold.',
  },
  description: {
    id: 'schemaBuilder.multiInstance.description',
    defaultMessage:
      'How many separate records of this class can end up in one section? Sections are split by CLASS, so several records of the SAME class can land together — and then a single-record schema returns only the first.',
    description:
      'Help under the Records per section choice of a document class in the schema builder. CLASS and SAME are capitalised for emphasis. A section is a run of pages of one class.',
  },
  oneLabel: {
    id: 'schemaBuilder.multiInstance.oneLabel',
    defaultMessage: 'One record',
    description: 'First option of the Records per section choice of a document class in the schema builder: a section holds one record.',
  },
  oneDescription: {
    id: 'schemaBuilder.multiInstance.oneDescription',
    defaultMessage: 'The normal case. Nothing changes.',
    description: 'Explanation under the One record option of the Records per section choice of a document class in the schema builder.',
  },
  designateLabel: {
    id: 'schemaBuilder.multiInstance.designateLabel',
    defaultMessage: 'Several — this class already lists them',
    description:
      'Second option of the Records per section choice of a document class in the schema builder: the class already has a list property holding the records. The phrase after the dash is quoted in the Resulting shape warning, so keep the two worded alike.',
  },
  designateUnavailable: {
    id: 'schemaBuilder.multiInstance.designateUnavailable',
    defaultMessage: 'Unavailable: this class has no array-of-objects property to designate.',
    description: 'Explanation under the disabled "Several — this class already lists them" option when the class has no list of objects.',
  },
  designateAvailable: {
    id: 'schemaBuilder.multiInstance.designateAvailable',
    defaultMessage:
      'Your schema already has an array of records. Name it and the section reports how many it found. No change to extraction output.',
    description:
      'Explanation under the "Several — this class already lists them" option of the Records per section choice of a document class in the schema builder.',
  },
  synthesizeLabel: {
    id: 'schemaBuilder.multiInstance.synthesizeLabel',
    defaultMessage: 'Several — wrap my single-record class',
    description:
      'Third option of the Records per section choice of a document class in the schema builder: the extraction wraps the class in a list of records.',
  },
  synthesizeDescription: {
    id: 'schemaBuilder.multiInstance.synthesizeDescription',
    defaultMessage:
      'Your schema describes one record; extraction returns a list of them. Changes the output shape — evaluation baselines must be migrated.',
    description:
      'Explanation under the "Several — wrap my single-record class" option of the Records per section choice of a document class in the schema builder.',
  },
  recordArrayLabel: {
    id: 'schemaBuilder.multiInstance.recordArrayLabel',
    defaultMessage: 'Record array',
    description: 'Label of the drop-down that picks which list property of the class holds the records, in the schema builder.',
  },
  recordArrayDescription: {
    id: 'schemaBuilder.multiInstance.recordArrayDescription',
    defaultMessage: 'The top-level array-of-objects property that holds one entry per record.',
    description: 'Help under the Record array drop-down of a document class in the schema builder.',
  },
  recordArrayRequired: {
    id: 'schemaBuilder.multiInstance.recordArrayRequired',
    defaultMessage: 'Select which array holds the records — until then this class saves as “One record”.',
    description:
      'Message under the Record array drop-down of a document class in the schema builder while no list is chosen. “One record” is the first option of the Records per section choice; keep the two worded alike.',
  },
  recordArrayPlaceholder: {
    id: 'schemaBuilder.multiInstance.recordArrayPlaceholder',
    defaultMessage: 'Select the record array',
    description: 'Placeholder of the Record array drop-down of a document class in the schema builder.',
  },
  notArrayOfObjects: {
    id: 'schemaBuilder.multiInstance.notArrayOfObjects',
    defaultMessage: '{name} (not an array of objects)',
    description:
      'Option of the Record array drop-down of a document class in the schema builder when the stored property cannot hold records. {name} is the property name, shown as stored.',
  },
  resultingShape: {
    id: 'schemaBuilder.multiInstance.resultingShape',
    defaultMessage: 'Resulting shape',
    description:
      'Header of the notice under the Records per section choice that shows the shape the extraction output gets when the class is wrapped in a list of records.',
  },
  shape: {
    id: 'schemaBuilder.multiInstance.shape',
    defaultMessage: "instances[ ] → {className} → '{' {fields} '}'",
    description:
      'Sketch of the extraction output shape when a class is wrapped in a list of records, shown in code style in the schema builder. "instances" is the name of the wrapper property and stays as it is. {className} is the class name, or the word for a document when it has none. {fields} is the comma-separated names of the first fields of the class, or a phrase for "your fields", with an ellipsis when there are more. The braces around {fields} are literal.',
  },
  shapeDocument: {
    id: 'schemaBuilder.multiInstance.shapeDocument',
    defaultMessage: 'Document',
    description: 'Name shown in the sketch of the output shape of a wrapped class in the schema builder when the class has no name.',
  },
  shapeFields: {
    id: 'schemaBuilder.multiInstance.shapeFields',
    defaultMessage: 'your fields',
    description: 'Text shown in the sketch of the output shape of a wrapped class in the schema builder when the class has no fields.',
  },
  collides: {
    id: 'schemaBuilder.multiInstance.collides',
    defaultMessage:
      'This class already declares a top-level <strong>instances</strong> property, which the wrapper would shadow. Rename it first — the configuration will be rejected on save.',
    description:
      'Warning in the Resulting shape notice of a document class in the schema builder. The <strong> tags mark a property name: "instances" is the name of the wrapper property and stays as it is.',
  },
  wrapper: {
    id: 'schemaBuilder.multiInstance.wrapper',
    defaultMessage:
      "This class's top level is nothing but the array <strong>{arrayName}</strong>, so it already looks like a packet of records — you would get <strong>instances[i].{arrayName}[j]</strong>, one level too many. Choose <strong>this class already lists them</strong> instead.",
    description:
      'Warning in the Resulting shape notice of a document class in the schema builder. {arrayName} is the name of the class\'s only property, shown as stored. "instances[i]" and "[j]" are code and stay as they are. The last bold phrase quotes the option "Several — this class already lists them"; keep the two worded alike.',
  },
  single: {
    id: 'schemaBuilder.multiInstance.single',
    defaultMessage:
      "Each entry is one complete record with all of this class's fields. Evaluation baselines for this class must be migrated to the same shape, or its accuracy will read as ~0.",
    description:
      'Note in the Resulting shape notice of a document class in the schema builder, when wrapping the class in a list of records is safe.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

const MODE_ONE = 'one';
const MODE_DESIGNATE = 'designate';
const MODE_SYNTHESIZE = 'synthesize';

/**
 * How many records of this class can one section hold? — ONE control, three
 * outcomes.
 *
 * This replaced two separate optional controls (an "Instance Array" select and a
 * "Multi-instance Sections" checkbox) that each disabled the other. That was
 * *safe* — the contradiction config-validate rejects was unreachable — but it
 * failed the user on the part that is actually hard. Two near-synonymous feature
 * names, one mysteriously greyed out, and the real question — *is my class one
 * record, or already a packet of records?* — never asked. Switching between them
 * meant knowing to clear the select before the checkbox re-enabled.
 *
 * As a radio group the exclusivity is structural rather than enforced, the
 * question is in the user's terms, the property picker appears only in the branch
 * that needs it, and the shape preview and the baseline-migration warning sit
 * against the option that carries them.
 */
const MultiInstanceModeField = ({
  selectedClass,
  onUpdateClass,
}: {
  selectedClass: SchemaClass;
  onUpdateClass: (updates: Record<string, unknown>) => void;
}): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  const properties = selectedClass.attributes?.properties || {};
  const propertyNames = Object.keys(properties);
  const arrayProps = arrayOfObjectPropertyNames(selectedClass);

  const designated = (selectedClass[X_AWS_IDP_INSTANCE_ARRAY] as string) || '';
  const synthesize = Boolean(selectedClass[X_AWS_IDP_MULTI_INSTANCE]);
  const storedMode = synthesize ? MODE_SYNTHESIZE : designated ? MODE_DESIGNATE : MODE_ONE;

  // "Designate, but no property chosen yet" is a real state and the schema cannot
  // express it — `x-aws-idp-instance-array` is either a name or absent, and absent
  // reads as "One record". Deriving the mode purely from the schema therefore made
  // Designate UNREACHABLE for the class that needs it most: with two or more
  // candidate arrays there is nothing to preselect, so the key stayed undefined, the
  // derived mode snapped straight back to "One record", and the picker never
  // rendered. Clicking the option did nothing at all, and the only way to configure
  // such a class was hand-editing YAML — the thing this control exists to avoid.
  //
  // So the radio holds its own state, seeded from the schema. `pendingMode` is
  // cleared whenever the schema catches up, so an external edit still wins.
  const [pendingMode, setPendingMode] = useState<string | null>(null);
  const mode = pendingMode ?? storedMode;
  useEffect(() => {
    if (pendingMode && pendingMode === storedMode) setPendingMode(null);
  }, [pendingMode, storedMode]);

  // A value set outside the UI (YAML/CLI), or left behind after the property's
  // type changed, is kept and flagged — never silently dropped. This key has had
  // one silent-erase bug already.
  //
  // The verdict comes from `designationProblem`, the SAME predicate the save gate
  // uses, so the two cannot disagree. It matters which way they disagreed before:
  // this used to be `!arrayProps.includes(designated)`, and `arrayProps` is
  // deliberately conservative (it only offers items that are plainly objects), so a
  // designation the backend accepts — `items` with a `oneOf`, or a `$ref`'d array
  // property — was labelled "will be rejected on save" while Save worked fine.
  const designationError = designated ? designationProblem(selectedClass, designated, intl) : null;
  const staleDesignation = Boolean(designationError);
  const collides = Object.prototype.hasOwnProperty.call(properties, 'instances');
  // Narrow on purpose: an internal array is NOT evidence of being a list wrapper.
  // An invoice with line_items[] is a single-instance document and Synthesize on
  // it correctly gives instances[i].line_items[j].
  const looksLikeAWrapper = arrayProps.length === 1 && propertyNames.length === 1;

  const selectMode = (next: string): void => {
    if (next === mode) return;
    // Every branch writes BOTH keys, so the mutual exclusion config-validate
    // enforces is structurally unreachable rather than merely checked.
    setPendingMode(next);
    if (next === MODE_ONE) {
      onUpdateClass({ [X_AWS_IDP_MULTI_INSTANCE]: undefined, [X_AWS_IDP_INSTANCE_ARRAY]: undefined });
    } else if (next === MODE_DESIGNATE) {
      // Preselect the only candidate — with one array there is no choice to make.
      // With several, the key stays undefined and the picker asks; `pendingMode`
      // is what keeps the mode selected while it does.
      onUpdateClass({
        [X_AWS_IDP_MULTI_INSTANCE]: undefined,
        [X_AWS_IDP_INSTANCE_ARRAY]: designated || (arrayProps.length === 1 ? arrayProps[0] : undefined),
      });
    } else {
      onUpdateClass({ [X_AWS_IDP_INSTANCE_ARRAY]: undefined, [X_AWS_IDP_MULTI_INSTANCE]: true });
    }
  };

  const designateOptions = [
    ...arrayProps.map((name) => ({ label: name, value: name })),
    // Keep a designation the picker would not have offered (set outside the UI, or
    // a shape the conservative filter skips) as a selectable option, so switching
    // away from it is a deliberate act rather than a silent reset on first render.
    ...(designated && !arrayProps.includes(designated)
      ? [
          {
            label: designationError ? intl.formatMessage(multiInstanceMessages.notArrayOfObjects, { name: designated }) : designated,
            value: designated,
          },
        ]
      : []),
  ];

  return (
    <FormField label={intl.formatMessage(multiInstanceMessages.label)} description={intl.formatMessage(multiInstanceMessages.description)}>
      <SpaceBetween size="xs">
        <RadioGroup
          readOnly={readOnly}
          value={mode}
          onChange={({ detail }) => selectMode(detail.value)}
          items={[
            {
              value: MODE_ONE,
              label: intl.formatMessage(multiInstanceMessages.oneLabel),
              description: intl.formatMessage(multiInstanceMessages.oneDescription),
            },
            {
              value: MODE_DESIGNATE,
              label: intl.formatMessage(multiInstanceMessages.designateLabel),
              description: intl.formatMessage(
                arrayProps.length === 0 ? multiInstanceMessages.designateUnavailable : multiInstanceMessages.designateAvailable,
              ),
              disabled: arrayProps.length === 0 && !staleDesignation,
            },
            {
              value: MODE_SYNTHESIZE,
              label: intl.formatMessage(multiInstanceMessages.synthesizeLabel),
              description: intl.formatMessage(multiInstanceMessages.synthesizeDescription),
            },
          ]}
        />

        {/* "Designate, nothing chosen yet" has no schema representation, so an unset
            key saves as One record. The picker says so rather than discarding the
            intent silently — it cannot be a save-blocking error. */}
        {mode === MODE_DESIGNATE && (
          <FormField
            label={intl.formatMessage(multiInstanceMessages.recordArrayLabel)}
            description={intl.formatMessage(multiInstanceMessages.recordArrayDescription)}
            errorText={designationError ?? (designated ? undefined : intl.formatMessage(multiInstanceMessages.recordArrayRequired))}
          >
            <Select
              readOnly={readOnly}
              selectedOption={designateOptions.find((o) => o.value === designated) || null}
              onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_INSTANCE_ARRAY]: detail.selectedOption.value || undefined })}
              options={designateOptions}
              placeholder={intl.formatMessage(multiInstanceMessages.recordArrayPlaceholder)}
            />
          </FormField>
        )}

        {mode === MODE_SYNTHESIZE && (
          <Alert
            type={collides || looksLikeAWrapper ? 'warning' : 'info'}
            header={intl.formatMessage(multiInstanceMessages.resultingShape)}
          >
            <SpaceBetween size="xxs">
              <Box variant="code">
                {intl.formatMessage(multiInstanceMessages.shape, {
                  className: selectedClass.name || intl.formatMessage(multiInstanceMessages.shapeDocument),
                  fields: `${propertyNames.slice(0, 4).join(', ') || intl.formatMessage(multiInstanceMessages.shapeFields)}${
                    propertyNames.length > 4 ? ', …' : ''
                  }`,
                })}
              </Box>
              {collides ? (
                <Box variant="p">
                  <FormattedMessage {...multiInstanceMessages.collides} values={{ strong }} />
                </Box>
              ) : looksLikeAWrapper ? (
                <Box variant="p">
                  <FormattedMessage {...multiInstanceMessages.wrapper} values={{ arrayName: arrayProps[0], strong }} />
                </Box>
              ) : (
                <Box variant="p">
                  <FormattedMessage {...multiInstanceMessages.single} />
                </Box>
              )}
            </SpaceBetween>
          </Alert>
        )}
      </SpaceBetween>
    </FormField>
  );
};

const messages = defineMessages<{
  unresolvedRef: { readonly refs: string; readonly count: number };
  excludeDescription: NoMessageValues;
  decisionModelDescriptionLabel: NoMessageValues;
  decisionModelDescriptionHelp: NoMessageValues;
  decisionModelDescriptionPlaceholder: NoMessageValues;
}>({
  decisionModelDescriptionLabel: {
    id: 'schemaBuilder.inspector.decisionModelDescription.label',
    defaultMessage: 'Decision Model Description (Optional)',
    description: 'Label of the optional per-class text field the decision-model section labeler reads, in the schema builder.',
  },
  decisionModelDescriptionHelp: {
    id: 'schemaBuilder.inspector.decisionModelDescription.help',
    defaultMessage:
      'Used instead of the class description when a decision model names the sections. Describe what the first page looks like, in a short phrase that tells this class apart from the others.',
    description: 'Help under the Decision Model Description field of a document class in the schema builder.',
  },
  decisionModelDescriptionPlaceholder: {
    id: 'schemaBuilder.inspector.decisionModelDescription.placeholder',
    defaultMessage: 'e.g., a typed formal letter with a salutation and a signature',
    description: 'Example text shown in the empty Decision Model Description field of a document class in the schema builder.',
  },
  unresolvedRef: {
    id: 'schemaBuilder.inspector.unresolvedRef',
    defaultMessage:
      'This attribute refers to {refs}, which {count, plural, one {is} other {are}} not resolved here: no definition of this class and no class of the configuration has that name, or the reference does not point into this class’s definitions (#/$defs/…). The editor and extraction cannot tell what it holds.',
    description:
      'Warning in the schema builder inspector when the selected attribute uses a JSON Schema $ref that cannot be resolved. {refs} is a comma-separated list of the references, such as #/$defs/Address; {count} is how many.',
  },
  excludeDescription: {
    id: 'schemaBuilder.inspector.excludeDescription',
    defaultMessage:
      'When checked, sections classified as this class are SKIPPED by downstream stages (extraction, assessment, summarization, policy rule validation, evaluation). Use for static boilerplate pages (instructions, legal notices, cover pages) that carry no extractable data.',
    description: 'Help under the Exclude from Processing checkbox of a document class in the schema builder.',
  },
});

const inspectorMessages = defineMessages<{
  policyClassProperties: NoMessageValues;
  classInspector: { readonly name: string };
  policyTypeLabel: NoMessageValues;
  documentTypeLabel: NoMessageValues;
  policyTypeDescription: NoMessageValues;
  documentTypeDescription: NoMessageValues;
  isPolicyType: NoMessageValues;
  isDocumentType: NoMessageValues;
  policyExportNote: NoMessageValues;
  documentExportNote: NoMessageValues;
  sharedClassTitle: NoMessageValues;
  sharedClassNote: NoMessageValues;
  policyClassDescriptionLabel: NoMessageValues;
  classDescriptionLabel: NoMessageValues;
  classDescriptionHelp: NoMessageValues;
  classDescriptionPlaceholder: NoMessageValues;
  documentNameRegexLabel: NoMessageValues;
  documentNameRegexHelpPolicy: NoMessageValues;
  documentNameRegexHelpDocument: NoMessageValues;
  documentNameRegexPlaceholderPolicy: NoMessageValues;
  documentNameRegexPlaceholderDocument: NoMessageValues;
  pageContentRegexLabel: NoMessageValues;
  pageContentRegexHelpPolicy: NoMessageValues;
  pageContentRegexHelpDocument: NoMessageValues;
  pageContentRegexPlaceholderPolicy: NoMessageValues;
  pageContentRegexPlaceholderDocument: NoMessageValues;
  excludeLabel: NoMessageValues;
  excludeCheckbox: NoMessageValues;
  exclusionReasonLabel: NoMessageValues;
  exclusionReasonHelp: NoMessageValues;
  exclusionReasonPlaceholder: NoMessageValues;
  extractionModelLabel: NoMessageValues;
  extractionModelHelp: NoMessageValues;
  extractionModelPlaceholder: NoMessageValues;
  escalationModelLabel: NoMessageValues;
  escalationModelHelp: NoMessageValues;
  escalationModelPlaceholder: NoMessageValues;
  systemPromptLabel: NoMessageValues;
  systemPromptHelp: NoMessageValues;
  promptPlaceholder: NoMessageValues;
  taskPromptLabel: NoMessageValues;
  taskPromptHelp: NoMessageValues;
  evaluationConfigHeader: NoMessageValues;
  overallMatchLabel: NoMessageValues;
  overallMatchHelp: NoMessageValues;
  usedInLabel: NoMessageValues;
  usedInHelp: { readonly count: number };
  noSelectionHeader: NoMessageValues;
  noSelectionBody: NoMessageValues;
  ruleProperties: NoMessageValues;
  propertyInspector: { readonly name: string };
  ruleNameLabel: NoMessageValues;
  attributeNameLabel: NoMessageValues;
  requiredField: NoMessageValues;
  ruleTypeLabel: NoMessageValues;
  typeLabel: NoMessageValues;
  ruleTypeHelp: NoMessageValues;
  typeHelp: NoMessageValues;
  refClassLabel: NoMessageValues;
  refClassHelp: NoMessageValues;
  refClassNone: NoMessageValues;
  refClassPlaceholder: NoMessageValues;
  goToClass: { readonly name: string };
  arrayItemTypeLabel: NoMessageValues;
  arrayItemTypeHelp: NoMessageValues;
  arrayItemSimple: { readonly type: string };
  arrayItemClass: { readonly name: string };
  descriptionLabel: NoMessageValues;
  ruleDescriptionHelp: NoMessageValues;
  ruleDescriptionPlaceholder: NoMessageValues;
  validationEngineLabel: NoMessageValues;
  validationEngineHelp: NoMessageValues;
  ruleIdLabel: NoMessageValues;
  ruleIdHelp: NoMessageValues;
  ruleIdPlaceholder: NoMessageValues;
  missingPageHeader: NoMessageValues;
  sourcePageTypesLabel: NoMessageValues;
  sourcePageTypesHelp: NoMessageValues;
  sourcePageTypesPlaceholder: NoMessageValues;
  sourcePageTypesEmpty: NoMessageValues;
  assessmentHeader: NoMessageValues;
  confidenceLabel: NoMessageValues;
  confidenceHelp: NoMessageValues;
  confidencePlaceholder: NoMessageValues;
  baselineHeader: NoMessageValues;
  evaluationMethodLabel: NoMessageValues;
  evaluationMethodHelp: NoMessageValues;
  evaluationMethodPlaceholder: NoMessageValues;
  matchThresholdLabel: NoMessageValues;
  matchThresholdHelp: NoMessageValues;
  defaultValue: { readonly value: string };
  evaluationThresholdLabel: NoMessageValues;
  evaluationThresholdHelp: NoMessageValues;
  evaluationWeightLabel: NoMessageValues;
  evaluationWeightHelp: NoMessageValues;
  hungarianTitle: NoMessageValues;
  hungarianNote: NoMessageValues;
}>({
  policyClassProperties: {
    id: 'schemaBuilder.inspector.policyClassProperties',
    defaultMessage: 'Policy Class Properties',
    description: 'Heading of the inspector of a selected policy class in the Policy Schema tab.',
  },
  classInspector: {
    id: 'schemaBuilder.inspector.classInspector',
    defaultMessage: 'Class Inspector: {name}',
    description: 'Heading of the inspector of a selected document class in the schema builder. {name} is the class name, shown as stored.',
  },
  policyTypeLabel: {
    id: 'schemaBuilder.inspector.policyTypeLabel',
    defaultMessage: 'Policy Type',
    description:
      'Label of the checkbox field marking a policy class as a top-level policy type, and title of the notice that explains it, in the schema builder.',
  },
  documentTypeLabel: {
    id: 'schemaBuilder.inspector.documentTypeLabel',
    defaultMessage: 'Document Type',
    description:
      'Label of the checkbox field marking a class as a top-level document type, and title of the notice that explains it, in the schema builder.',
  },
  policyTypeDescription: {
    id: 'schemaBuilder.inspector.policyTypeDescription',
    defaultMessage: 'Policy types become top-level schemas. Uncheck this for non-policy-type classes.',
    description: 'Help under the Policy Type checkbox of a policy class in the schema builder.',
  },
  documentTypeDescription: {
    id: 'schemaBuilder.inspector.documentTypeDescription',
    defaultMessage: 'Document types become top-level schemas. Shared classes are reusable definitions.',
    description: 'Help under the Document Type checkbox of a class in the schema builder.',
  },
  isPolicyType: {
    id: 'schemaBuilder.inspector.isPolicyType',
    defaultMessage: 'This is a policy type',
    description: 'Text of the checkbox that marks a policy class as a policy type in the schema builder.',
  },
  isDocumentType: {
    id: 'schemaBuilder.inspector.isDocumentType',
    defaultMessage: 'This is a document type',
    description: 'Text of the checkbox that marks a class as a document type in the schema builder.',
  },
  policyExportNote: {
    id: 'schemaBuilder.inspector.policyExportNote',
    defaultMessage:
      'This class will be exported as a standalone JSON schema. Each policy type schema will only include $defs for classes it actually references, keeping schemas minimal and focused.',
    description:
      'Notice under the Policy Type checkbox of a policy class marked as a policy type, in the schema builder. $defs is the JSON Schema keyword and stays as it is.',
  },
  documentExportNote: {
    id: 'schemaBuilder.inspector.documentExportNote',
    defaultMessage:
      'This class will be exported as a standalone JSON schema. Each document type schema will only include $defs for classes it actually references, keeping schemas minimal and focused.',
    description:
      'Notice under the Document Type checkbox of a class marked as a document type, in the schema builder. $defs is the JSON Schema keyword and stays as it is.',
  },
  sharedClassTitle: {
    id: 'schemaBuilder.inspector.sharedClassTitle',
    defaultMessage: 'Shared Class',
    description: 'Title of the notice shown for a class that is not a document type in the schema builder.',
  },
  sharedClassNote: {
    id: 'schemaBuilder.inspector.sharedClassNote',
    defaultMessage:
      'This class is available to be referenced by document types and other classes. It will only appear in the $defs section of schemas that reference it.',
    description:
      'Notice for a class that is not a document type in the schema builder. $defs is the JSON Schema keyword and stays as it is.',
  },
  policyClassDescriptionLabel: {
    id: 'schemaBuilder.inspector.policyClassDescriptionLabel',
    defaultMessage: 'Policy Class Description',
    description: 'Label of the description field of a policy class in the schema builder.',
  },
  classDescriptionLabel: {
    id: 'schemaBuilder.inspector.classDescriptionLabel',
    defaultMessage: 'Class Description',
    description: 'Label of the description field of a class in the schema builder.',
  },
  classDescriptionHelp: {
    id: 'schemaBuilder.inspector.classDescriptionHelp',
    defaultMessage: 'Describe the purpose of this class',
    description: 'Help under the description field of a class in the schema builder.',
  },
  classDescriptionPlaceholder: {
    id: 'schemaBuilder.inspector.classDescriptionPlaceholder',
    defaultMessage: 'Describe what this class represents',
    description: 'Placeholder of the description field of a class in the schema builder.',
  },
  documentNameRegexLabel: {
    id: 'schemaBuilder.inspector.documentNameRegexLabel',
    defaultMessage: 'Document Name Regex',
    description:
      'Label of the field holding a regular expression matched against the document name, on a document type class in the schema builder.',
  },
  documentNameRegexHelpPolicy: {
    id: 'schemaBuilder.inspector.documentNameRegexHelpPolicy',
    defaultMessage:
      'Pattern to match document ID/name. When matched, instantly classifies all pages as this type policy (single-class configs only). Use case-insensitive patterns like (?i).*(bank[_ -]?statement).*',
    description:
      'Help under the Document Name Regex field of a policy type class in the schema builder. The regular expression after "like" is an example and stays as it is.',
  },
  documentNameRegexHelpDocument: {
    id: 'schemaBuilder.inspector.documentNameRegexHelpDocument',
    defaultMessage:
      'Pattern to match document ID/name. When matched, instantly classifies all pages as this type (single-class configs only). Use case-insensitive patterns like (?i).*(invoice|bill).*',
    description:
      'Help under the Document Name Regex field of a document type class in the schema builder. The regular expression after "like" is an example and stays as it is.',
  },
  documentNameRegexPlaceholderPolicy: {
    id: 'schemaBuilder.inspector.documentNameRegexPlaceholderPolicy',
    defaultMessage: 'e.g., (?i).*(bank[_ -]?statement).*',
    description:
      'Example shown in the empty Document Name Regex field of a policy type class in the schema builder. The regular expression stays as it is.',
  },
  documentNameRegexPlaceholderDocument: {
    id: 'schemaBuilder.inspector.documentNameRegexPlaceholderDocument',
    defaultMessage: 'e.g., (?i).*(invoice|bill).*',
    description:
      'Example shown in the empty Document Name Regex field of a document type class in the schema builder. The regular expression stays as it is.',
  },
  pageContentRegexLabel: {
    id: 'schemaBuilder.inspector.pageContentRegexLabel',
    defaultMessage: 'Page Content Regex',
    description:
      'Label of the field holding a regular expression matched against the text of a page, on a document type class in the schema builder.',
  },
  pageContentRegexHelpPolicy: {
    id: 'schemaBuilder.inspector.pageContentRegexHelpPolicy',
    defaultMessage:
      'Pattern to match page text content. When matched, classifies the document as this policy. Use case-insensitive patterns like (?i)(statement\\s+period|account\\s+summary)',
    description:
      'Help under the Page Content Regex field of a policy type class in the schema builder. The regular expression after "like" is an example and stays as it is.',
  },
  pageContentRegexHelpDocument: {
    id: 'schemaBuilder.inspector.pageContentRegexHelpDocument',
    defaultMessage:
      'Pattern to match page text content. When matched during page-level classification, classifies the page as this type. Use case-insensitive patterns like (?i)(invoice\\s+number|amount\\s+due)',
    description:
      'Help under the Page Content Regex field of a document type class in the schema builder. The regular expression after "like" is an example and stays as it is.',
  },
  pageContentRegexPlaceholderPolicy: {
    id: 'schemaBuilder.inspector.pageContentRegexPlaceholderPolicy',
    defaultMessage: 'e.g., (?i)(statement\\s+period)',
    description:
      'Example shown in the empty Page Content Regex field of a policy type class in the schema builder. The regular expression stays as it is.',
  },
  pageContentRegexPlaceholderDocument: {
    id: 'schemaBuilder.inspector.pageContentRegexPlaceholderDocument',
    defaultMessage: 'e.g., (?i)(invoice\\s+number|bill\\s+to)',
    description:
      'Example shown in the empty Page Content Regex field of a document type class in the schema builder. The regular expression stays as it is.',
  },
  excludeLabel: {
    id: 'schemaBuilder.inspector.excludeLabel',
    defaultMessage: 'Exclude from Processing (Optional)',
    description: 'Label of the checkbox field that has the pipeline skip a document class, in the schema builder.',
  },
  excludeCheckbox: {
    id: 'schemaBuilder.inspector.excludeCheckbox',
    defaultMessage: 'Skip downstream processing for this class',
    description: 'Text of the checkbox that has the pipeline skip a document class, in the schema builder.',
  },
  exclusionReasonLabel: {
    id: 'schemaBuilder.inspector.exclusionReasonLabel',
    defaultMessage: 'Exclusion Reason (Optional)',
    description: 'Label of the field holding the short reason a document class is skipped, in the schema builder.',
  },
  exclusionReasonHelp: {
    id: 'schemaBuilder.inspector.exclusionReasonHelp',
    defaultMessage:
      'Short category shown in the UI Sections panel as a "Skipped: \'<\'reason>" badge and in the evaluation markdown report. Common values: "instructions", "legal", "cover-page", "boilerplate". Only used when "Exclude from Processing" is checked.',
    description:
      'Help under the Exclusion Reason field of a document class in the schema builder. "Skipped: <reason>" shows the badge text, in which <reason> stands for the reason typed. The quoted common values are example reasons; "Exclude from Processing" is the label of the checkbox above.',
  },
  exclusionReasonPlaceholder: {
    id: 'schemaBuilder.inspector.exclusionReasonPlaceholder',
    defaultMessage: 'e.g., instructions',
    description: 'Example shown in the empty Exclusion Reason field of a document class in the schema builder.',
  },
  extractionModelLabel: {
    id: 'schemaBuilder.inspector.extractionModelLabel',
    defaultMessage: 'Extraction Model Override (Optional)',
    description: 'Label of the drop-down that picks the extraction model of a document class, in the schema builder.',
  },
  extractionModelHelp: {
    id: 'schemaBuilder.inspector.extractionModelHelp',
    defaultMessage:
      'Override the global extraction model for this class. When set, this model is used instead of the global extraction.model setting. Select empty to use the default.',
    description:
      'Help under the Extraction Model Override drop-down of a document class in the schema builder. extraction.model is a configuration setting name and stays as it is.',
  },
  extractionModelPlaceholder: {
    id: 'schemaBuilder.inspector.extractionModelPlaceholder',
    defaultMessage: 'Select model override',
    description: 'Placeholder of the Extraction Model Override drop-down of a document class in the schema builder.',
  },
  escalationModelLabel: {
    id: 'schemaBuilder.inspector.escalationModelLabel',
    defaultMessage: 'Escalation Model Override (Optional)',
    description:
      'Label of the drop-down that picks the model used to re-extract failing fields of a document class, in the schema builder.',
  },
  escalationModelHelp: {
    id: 'schemaBuilder.inspector.escalationModelHelp',
    defaultMessage:
      "When Schema Validation is enabled with Fail Action 'escalate', failing fields for this class are re-extracted with this stronger model. Overrides the global extraction.agentic.validation.escalation_model. Select empty to use the global default.",
    description:
      "Help under the Escalation Model Override drop-down of a document class in the schema builder. Schema Validation and Fail Action are setting names of the configuration editor, and 'escalate' is the value of that setting. extraction.agentic.validation.escalation_model is a configuration setting name and stays as it is.",
  },
  escalationModelPlaceholder: {
    id: 'schemaBuilder.inspector.escalationModelPlaceholder',
    defaultMessage: 'Select escalation model override',
    description: 'Placeholder of the Escalation Model Override drop-down of a document class in the schema builder.',
  },
  systemPromptLabel: {
    id: 'schemaBuilder.inspector.systemPromptLabel',
    defaultMessage: 'Extraction System Prompt Override (Optional)',
    description: 'Label of the field holding the extraction system prompt of a document class, in the schema builder.',
  },
  systemPromptHelp: {
    id: 'schemaBuilder.inspector.systemPromptHelp',
    defaultMessage:
      'Override the global extraction system prompt for this class. When set, this prompt is used instead of the global extraction.system_prompt setting. Leave blank to use the default.',
    description:
      'Help under the Extraction System Prompt Override field of a document class in the schema builder. extraction.system_prompt is a configuration setting name and stays as it is.',
  },
  promptPlaceholder: {
    id: 'schemaBuilder.inspector.promptPlaceholder',
    defaultMessage: 'Use global default',
    description:
      'Placeholder of the empty extraction system prompt and task prompt override fields of a document class in the schema builder.',
  },
  taskPromptLabel: {
    id: 'schemaBuilder.inspector.taskPromptLabel',
    defaultMessage: 'Extraction Task Prompt Override (Optional)',
    description: 'Label of the field holding the extraction task prompt of a document class, in the schema builder.',
  },
  taskPromptHelp: {
    id: 'schemaBuilder.inspector.taskPromptHelp',
    defaultMessage:
      "Override the global extraction task prompt for this class. Leave blank to use the default. Supports the same placeholders as the global task prompt: '{'DOCUMENT_CLASS'}', '{'ATTRIBUTE_NAMES_AND_DESCRIPTIONS'}', '{'FEW_SHOT_EXAMPLES'}', '{'DOCUMENT_TEXT'}', '{'DOCUMENT_IMAGE'}', and <'<'CACHEPOINT>>.",
    description:
      'Help under the Extraction Task Prompt Override field of a document class in the schema builder. The upper-case names in braces and <<CACHEPOINT>> are prompt placeholders that must stay exactly as written, braces and angle brackets included.',
  },
  evaluationConfigHeader: {
    id: 'schemaBuilder.inspector.evaluationConfigHeader',
    defaultMessage: 'Evaluation Configuration',
    description: 'Sub-heading of the evaluation settings of a document class in the schema builder.',
  },
  overallMatchLabel: {
    id: 'schemaBuilder.inspector.overallMatchLabel',
    defaultMessage: 'Overall Match Threshold',
    description:
      'Label of the field holding the document-level match threshold of a document class used in baseline evaluation, in the schema builder.',
  },
  overallMatchHelp: {
    id: 'schemaBuilder.inspector.overallMatchHelp',
    defaultMessage: 'Minimum weighted score for document-level baseline evaluation match (0-1)',
    description: 'Help under the Overall Match Threshold field of a document class in the schema builder. (0-1) is the range accepted.',
  },
  usedInLabel: {
    id: 'schemaBuilder.inspector.usedInLabel',
    defaultMessage: 'Used In',
    description: 'Label of the list of attributes that reference the selected class, in the schema builder.',
  },
  usedInHelp: {
    id: 'schemaBuilder.inspector.usedInHelp',
    defaultMessage: '{count, plural, one {This class is referenced by # attribute} other {This class is referenced by # attributes}}',
    description:
      'Help under the Used In label of a class in the schema builder. {count} is the number of attributes of other classes that reference it.',
  },
  noSelectionHeader: {
    id: 'schemaBuilder.inspector.noSelectionHeader',
    defaultMessage: 'No Selection',
    description: 'Heading of the inspector of the schema builder when no class or attribute is selected.',
  },
  noSelectionBody: {
    id: 'schemaBuilder.inspector.noSelectionBody',
    defaultMessage: 'Select a class or attribute from the canvas to edit its properties',
    description: 'Text of the inspector of the schema builder when no class or attribute is selected.',
  },
  ruleProperties: {
    id: 'schemaBuilder.inspector.ruleProperties',
    defaultMessage: 'Rule Properties',
    description: 'Heading of the inspector of a selected policy rule in the Policy Schema tab.',
  },
  propertyInspector: {
    id: 'schemaBuilder.inspector.propertyInspector',
    defaultMessage: 'Property Inspector: {name}',
    description: 'Heading of the inspector of a selected attribute in the schema builder. {name} is the attribute name, shown as stored.',
  },
  ruleNameLabel: {
    id: 'schemaBuilder.inspector.ruleNameLabel',
    defaultMessage: 'Rule Name',
    description: 'Label of the name field of a policy rule in the schema builder.',
  },
  attributeNameLabel: {
    id: 'schemaBuilder.inspector.attributeNameLabel',
    defaultMessage: 'Attribute Name',
    description: 'Label of the name field of an attribute in the schema builder.',
  },
  requiredField: {
    id: 'schemaBuilder.inspector.requiredField',
    defaultMessage: 'Required field',
    description: 'Text of the checkbox that marks an attribute as required, in the schema builder.',
  },
  ruleTypeLabel: {
    id: 'schemaBuilder.inspector.ruleTypeLabel',
    defaultMessage: 'Rule Output Data Type',
    description: 'Label of the type drop-down of a policy rule in the schema builder.',
  },
  typeLabel: {
    id: 'schemaBuilder.inspector.typeLabel',
    defaultMessage: 'Type',
    description: 'Label of the type drop-down of an attribute in the schema builder.',
  },
  ruleTypeHelp: {
    id: 'schemaBuilder.inspector.ruleTypeHelp',
    defaultMessage: 'The type of data this rule outputs',
    description: 'Help under the type drop-down of a policy rule in the schema builder.',
  },
  typeHelp: {
    id: 'schemaBuilder.inspector.typeHelp',
    defaultMessage: 'JSON Schema type for this attribute',
    description: 'Help under the type drop-down of an attribute in the schema builder. JSON Schema is the name of the standard.',
  },
  refClassLabel: {
    id: 'schemaBuilder.inspector.refClassLabel',
    defaultMessage: 'Reference Existing Class (Optional)',
    description: 'Label of the drop-down that makes an object attribute refer to a class, in the schema builder.',
  },
  refClassHelp: {
    id: 'schemaBuilder.inspector.refClassHelp',
    defaultMessage: 'Link to a reusable class definition instead of defining properties inline',
    description: 'Help under the Reference Existing Class drop-down of an object attribute in the schema builder.',
  },
  refClassNone: {
    id: 'schemaBuilder.inspector.refClassNone',
    defaultMessage: 'None (inline properties)',
    description:
      'First option of the Reference Existing Class drop-down of an object attribute in the schema builder: no reference, the properties are declared in the attribute.',
  },
  refClassPlaceholder: {
    id: 'schemaBuilder.inspector.refClassPlaceholder',
    defaultMessage: 'Select a class to reference',
    description: 'Placeholder of the Reference Existing Class drop-down of an object attribute in the schema builder.',
  },
  goToClass: {
    id: 'schemaBuilder.inspector.goToClass',
    defaultMessage: 'Go to {name} class',
    description:
      'Button under the class drop-down of an attribute in the schema builder that opens the referenced class. {name} is the class name, shown as stored.',
  },
  arrayItemTypeLabel: {
    id: 'schemaBuilder.inspector.arrayItemTypeLabel',
    defaultMessage: 'Array Item Type',
    description: 'Label of the drop-down that picks what the items of a list attribute are, in the schema builder.',
  },
  arrayItemTypeHelp: {
    id: 'schemaBuilder.inspector.arrayItemTypeHelp',
    defaultMessage: 'Define what each item in the array should be',
    description: 'Help under the Array Item Type drop-down of a list attribute in the schema builder.',
  },
  arrayItemSimple: {
    id: 'schemaBuilder.inspector.arrayItemSimple',
    defaultMessage: 'Simple ({type})',
    description:
      'Option of the Array Item Type drop-down of a list attribute in the schema builder: the items are plain values. {type} is the JSON Schema type keyword of the items, shown as stored (string, number).',
  },
  arrayItemClass: {
    id: 'schemaBuilder.inspector.arrayItemClass',
    defaultMessage: 'Class: {name}',
    description:
      'Option of the Array Item Type drop-down of a list attribute in the schema builder: the items are objects of a class. {name} is the class name, shown as stored.',
  },
  descriptionLabel: {
    id: 'schemaBuilder.inspector.descriptionLabel',
    defaultMessage: 'Description',
    description: 'Label of the description field of a policy rule in the schema builder.',
  },
  ruleDescriptionHelp: {
    id: 'schemaBuilder.inspector.ruleDescriptionHelp',
    defaultMessage: 'Describe what information this rule validates and provide specific instructions.',
    description: 'Help under the description field of a policy rule in the schema builder.',
  },
  ruleDescriptionPlaceholder: {
    id: 'schemaBuilder.inspector.ruleDescriptionPlaceholder',
    defaultMessage: 'e.g., Validates that the patient consent form is properly signed',
    description: 'Example shown in the empty description field of a policy rule in the schema builder.',
  },
  validationEngineLabel: {
    id: 'schemaBuilder.inspector.validationEngineLabel',
    defaultMessage: 'Validation Engine',
    description: 'Label of the drop-down that picks how a policy rule is checked, in the schema builder.',
  },
  validationEngineHelp: {
    id: 'schemaBuilder.inspector.validationEngineHelp',
    defaultMessage: 'Choose the engine for validating this rule',
    description: 'Help under the Validation Engine drop-down of a policy rule in the schema builder.',
  },
  ruleIdLabel: {
    id: 'schemaBuilder.inspector.ruleIdLabel',
    defaultMessage: 'Rule ID',
    description: 'Label of the field holding the identifier of a policy rule, in the schema builder.',
  },
  ruleIdHelp: {
    id: 'schemaBuilder.inspector.ruleIdHelp',
    defaultMessage: 'Unique identifier for this rule (e.g., coverage_income_ratio)',
    description:
      'Help under the Rule ID field of a policy rule in the schema builder. coverage_income_ratio is an example identifier and stays as it is.',
  },
  ruleIdPlaceholder: {
    id: 'schemaBuilder.inspector.ruleIdPlaceholder',
    defaultMessage: 'e.g., coverage_income_ratio',
    description: 'Example shown in the empty Rule ID field of a policy rule in the schema builder. The identifier stays as it is.',
  },
  missingPageHeader: {
    id: 'schemaBuilder.inspector.missingPageHeader',
    defaultMessage: 'Missing-Page Handling',
    description: 'Sub-heading of the settings of an attribute that depend on which page types are present, in the schema builder.',
  },
  sourcePageTypesLabel: {
    id: 'schemaBuilder.inspector.sourcePageTypesLabel',
    defaultMessage: 'Source Page Types (Optional)',
    description: 'Label of the multi-select that picks the page types an attribute is sourced from, in the schema builder.',
  },
  sourcePageTypesHelp: {
    id: 'schemaBuilder.inspector.sourcePageTypesHelp',
    defaultMessage:
      'Page sub-types this property is sourced from. If none of the selected page types are present in a section, the property is treated as MISSING per extraction.missing_field_handling config (instead of being silently empty/BLANK).',
    description:
      'Help under the Source Page Types multi-select of an attribute in the schema builder. MISSING and BLANK are values of the extraction output and stay as they are. extraction.missing_field_handling is a configuration setting name and stays as it is.',
  },
  sourcePageTypesPlaceholder: {
    id: 'schemaBuilder.inspector.sourcePageTypesPlaceholder',
    defaultMessage: 'Select page types where this field appears',
    description: 'Placeholder of the Source Page Types multi-select of an attribute in the schema builder.',
  },
  sourcePageTypesEmpty: {
    id: 'schemaBuilder.inspector.sourcePageTypesEmpty',
    defaultMessage: 'No page types declared on the parent class',
    description: 'Text of the Source Page Types multi-select of an attribute in the schema builder when its class declares no page types.',
  },
  assessmentHeader: {
    id: 'schemaBuilder.inspector.assessmentHeader',
    defaultMessage: 'Assessment Configuration',
    description: 'Sub-heading of the assessment settings of an attribute in the schema builder.',
  },
  confidenceLabel: {
    id: 'schemaBuilder.inspector.confidenceLabel',
    defaultMessage: 'Confidence Threshold',
    description: 'Label of the field holding the confidence threshold of an attribute, in the schema builder.',
  },
  confidenceHelp: {
    id: 'schemaBuilder.inspector.confidenceHelp',
    defaultMessage: 'Minimum confidence score for extraction quality - triggers alert if below this threshold (0-1)',
    description: 'Help under the Confidence Threshold field of an attribute in the schema builder. (0-1) is the range accepted.',
  },
  confidencePlaceholder: {
    id: 'schemaBuilder.inspector.confidencePlaceholder',
    defaultMessage: 'e.g., 0.9',
    description: 'Example shown in the empty Confidence Threshold field of an attribute in the schema builder. The number is an example.',
  },
  baselineHeader: {
    id: 'schemaBuilder.inspector.baselineHeader',
    defaultMessage: 'Evaluation Configuration (Baseline Accuracy)',
    description:
      'Sub-heading of the evaluation settings of an attribute, used when comparing extraction with a baseline, in the schema builder.',
  },
  evaluationMethodLabel: {
    id: 'schemaBuilder.inspector.evaluationMethodLabel',
    defaultMessage: 'Evaluation Method',
    description: 'Label of the drop-down that picks how an attribute is compared with its baseline value, in the schema builder.',
  },
  evaluationMethodHelp: {
    id: 'schemaBuilder.inspector.evaluationMethodHelp',
    defaultMessage: 'Comparison algorithm for baseline accuracy assessment',
    description: 'Help under the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  evaluationMethodPlaceholder: {
    id: 'schemaBuilder.inspector.evaluationMethodPlaceholder',
    defaultMessage: 'Select evaluation method',
    description: 'Placeholder of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  matchThresholdLabel: {
    id: 'schemaBuilder.inspector.matchThresholdLabel',
    defaultMessage: 'Match Threshold',
    description: 'Label of the field holding the minimum score for matching two items of a list of objects, in the schema builder.',
  },
  matchThresholdHelp: {
    id: 'schemaBuilder.inspector.matchThresholdHelp',
    defaultMessage: 'Minimum score for matching items in the array (0-1). Stickler uses Hungarian algorithm to find optimal item pairing.',
    description:
      'Help under the Match Threshold field of a list attribute in the schema builder. Stickler is the name of the evaluation library and Hungarian the name of the algorithm.',
  },
  defaultValue: {
    id: 'schemaBuilder.inspector.defaultValue',
    defaultMessage: 'Default: {value}',
    description:
      'Placeholder of a threshold field of an attribute in the schema builder. {value} is the default number, written with a decimal point as the field itself writes it.',
  },
  evaluationThresholdLabel: {
    id: 'schemaBuilder.inspector.evaluationThresholdLabel',
    defaultMessage: 'Evaluation Threshold',
    description: 'Label of the field holding the minimum similarity score of an attribute, in the schema builder.',
  },
  evaluationThresholdHelp: {
    id: 'schemaBuilder.inspector.evaluationThresholdHelp',
    defaultMessage: 'Minimum similarity score to consider a baseline match (0-1)',
    description: 'Help under the Evaluation Threshold field of an attribute in the schema builder. (0-1) is the range accepted.',
  },
  evaluationWeightLabel: {
    id: 'schemaBuilder.inspector.evaluationWeightLabel',
    defaultMessage: 'Evaluation Weight',
    description: 'Label of the field holding how much an attribute counts in the evaluation score, in the schema builder.',
  },
  evaluationWeightHelp: {
    id: 'schemaBuilder.inspector.evaluationWeightHelp',
    defaultMessage: 'Field importance for business criticality (1.0=normal, 2.0=critical, 0.5=optional)',
    description: 'Help under the Evaluation Weight field of an attribute in the schema builder. The numbers are example weights.',
  },
  hungarianTitle: {
    id: 'schemaBuilder.inspector.hungarianTitle',
    defaultMessage: 'Hungarian Matching',
    description:
      'Title of the notice shown when an attribute is a list of objects compared with the Hungarian method, in the schema builder. Hungarian is the name of the algorithm.',
  },
  hungarianNote: {
    id: 'schemaBuilder.inspector.hungarianNote',
    defaultMessage:
      'Stickler uses the Hungarian algorithm to find the optimal pairing between expected and actual list items. The match threshold you set applies to individual item comparisons.',
    description:
      'Notice under the Hungarian Matching title in the schema builder. Stickler is the name of the evaluation library and Hungarian the name of the algorithm.',
  },
});

const SchemaInspector = ({
  selectedClass = null,
  selectedAttribute = null,
  selectedAttributeName = null,
  onUpdate,
  onUpdateClass = () => {},
  onRenameAttribute = () => true,
  availableClasses = [],
  isRequired = false,
  onToggleRequired = () => {},
  onNavigateToClass = null,
  onNavigateToAttribute = null,
  isRuleSchema = false,
  specificityFinding = null,
}: SchemaInspectorProps): React.JSX.Element => {
  const readOnly = useSchemaBuilderReadOnly();
  const intl = useIntl();
  // A hook-only profile (model_routing.require_lambda_hook) offers a class only the
  // global default or LambdaHook for each model override the policy can hook.
  const hookOnly = useEditedProfileHookOnly();
  const hookOnlyOverride = (key: string): boolean => hookOnly && isHookableSchemaKey(key);
  const overrideOptions = (key: string) =>
    localizeOptions(
      intl,
      hookOnlyOverride(key)
        ? [
            ...EXTRACTION_MODEL_OVERRIDE_OPTIONS.filter((option) => option.value === ''),
            { label: HOOK_ONLY_POLICY.lambdaHookModel, value: HOOK_ONLY_POLICY.lambdaHookModel },
          ]
        : EXTRACTION_MODEL_OVERRIDE_OPTIONS,
    );
  const typeOptions = localizeOptions(intl, TYPE_OPTIONS);
  const validationEngineOptions = localizeOptions(intl, VALIDATION_ENGINE_OPTIONS);
  const overrideConstraint = (key: string): string | undefined =>
    hookOnlyOverride(key) ? intl.formatMessage(hookOnlyFieldMessages.schemaOverride) : undefined;
  const overrideWarning = (key: string, value: unknown): string | undefined =>
    hookOnlyOverride(key) && typeof value === 'string' && value !== '' && value !== HOOK_ONLY_POLICY.lambdaHookModel
      ? intl.formatMessage(hookOnlyFieldMessages.valueNotAllowed, { value })
      : undefined;

  // Every hook runs before the early returns below, so that selecting a class after an
  // attribute (or the reverse) renders the same hooks in the same order.
  const [attributeLabel, setAttributeLabel] = useState(selectedAttributeName || '');

  useEffect(() => {
    setAttributeLabel(selectedAttributeName || '');
  }, [selectedAttributeName]);

  // When loading an existing schema with an invalid validation engine value,
  // overwrite it with "llm" (Requirement 8.6). Only for a selected attribute: the
  // class view below edits the class, not this attribute.
  useEffect(() => {
    if (isRuleSchema && selectedAttribute && selectedAttributeName && !readOnly) {
      const currentValue = selectedAttribute[X_AWS_IDP_VALIDATION_ENGINE] as string | undefined;
      if (currentValue !== undefined && currentValue !== null) {
        const isValid = VALIDATION_ENGINE_OPTIONS.some((opt) => opt.value === currentValue);
        if (!isValid) {
          onUpdate({ [X_AWS_IDP_VALIDATION_ENGINE]: 'llm' });
        }
      }
    }
  }, [isRuleSchema, selectedAttribute, selectedAttributeName, onUpdate, readOnly]);

  // Show class-level settings when class is selected but no attribute is selected
  if (selectedClass && (!selectedAttribute || !selectedAttributeName)) {
    // Find where this class is being used
    const usedIn: UsageInfo[] = [];
    if (availableClasses) {
      availableClasses.forEach((cls) => {
        if (cls.id === selectedClass.id) return; // Skip self

        const properties = cls.attributes?.properties || {};
        Object.entries(properties).forEach(([attrName, attrSchema]) => {
          // Check if attribute references this class
          if (attrSchema.$ref === `#/$defs/${selectedClass.name}`) {
            usedIn.push({
              className: cls.name,
              classId: cls.id,
              attributeName: attrName,
              type: 'object',
            });
          } else if (attrSchema.items?.$ref === `#/$defs/${selectedClass.name}`) {
            usedIn.push({
              className: cls.name,
              classId: cls.id,
              attributeName: attrName,
              type: 'array',
            });
          }
        });
      });
    }

    return (
      <Box>
        <Header variant="h3">
          {isRuleSchema
            ? intl.formatMessage(inspectorMessages.policyClassProperties)
            : intl.formatMessage(inspectorMessages.classInspector, { name: selectedClass.name })}
        </Header>
        <SpaceBetween size="m">
          <FormField
            label={intl.formatMessage(isRuleSchema ? inspectorMessages.policyTypeLabel : inspectorMessages.documentTypeLabel)}
            description={intl.formatMessage(
              isRuleSchema ? inspectorMessages.policyTypeDescription : inspectorMessages.documentTypeDescription,
            )}
          >
            <Checkbox
              readOnly={readOnly}
              checked={(selectedClass[X_AWS_IDP_DOCUMENT_TYPE] as boolean) || false}
              onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_DOCUMENT_TYPE]: detail.checked })}
            >
              {intl.formatMessage(isRuleSchema ? inspectorMessages.isPolicyType : inspectorMessages.isDocumentType)}
            </Checkbox>
          </FormField>

          {selectedClass[X_AWS_IDP_DOCUMENT_TYPE] ? (
            <Alert type="info">
              <strong>{intl.formatMessage(isRuleSchema ? inspectorMessages.policyTypeLabel : inspectorMessages.documentTypeLabel)}</strong>
              <br />
              {intl.formatMessage(isRuleSchema ? inspectorMessages.policyExportNote : inspectorMessages.documentExportNote)}
            </Alert>
          ) : (
            !isRuleSchema && (
              <Alert type="info">
                <strong>{intl.formatMessage(inspectorMessages.sharedClassTitle)}</strong>
                <br />
                {intl.formatMessage(inspectorMessages.sharedClassNote)}
              </Alert>
            )
          )}

          <FormField
            label={intl.formatMessage(
              isRuleSchema ? inspectorMessages.policyClassDescriptionLabel : inspectorMessages.classDescriptionLabel,
            )}
            description={intl.formatMessage(inspectorMessages.classDescriptionHelp)}
          >
            <Textarea
              readOnly={readOnly}
              value={selectedClass.description || ''}
              onChange={({ detail }) => onUpdateClass({ description: detail.value || undefined })}
              rows={3}
              placeholder={intl.formatMessage(inspectorMessages.classDescriptionPlaceholder)}
            />
          </FormField>

          {!isRuleSchema && (
            <FormField
              label={intl.formatMessage(messages.decisionModelDescriptionLabel)}
              description={intl.formatMessage(messages.decisionModelDescriptionHelp)}
            >
              <Textarea
                readOnly={readOnly}
                value={(selectedClass[X_AWS_IDP_DECISION_MODEL_DESCRIPTION] as string) || ''}
                onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_DECISION_MODEL_DESCRIPTION]: detail.value || undefined })}
                rows={2}
                placeholder={intl.formatMessage(messages.decisionModelDescriptionPlaceholder)}
              />
            </FormField>
          )}

          {/* Only for a class Policy Discovery built: one with an upload record (#608). */}
          {isRuleSchema &&
            Array.isArray(selectedClass[X_AWS_IDP_POLICY_UPLOADS]) &&
            (selectedClass[X_AWS_IDP_POLICY_UPLOADS] as unknown[]).length > 0 && (
              <PolicyUploadHistory uploads={selectedClass[X_AWS_IDP_POLICY_UPLOADS]} />
            )}

          {!!selectedClass[X_AWS_IDP_DOCUMENT_TYPE] && (
            <>
              {!isRuleSchema && (
                <ExamplesEditor
                  examples={(selectedClass[X_AWS_IDP_EXAMPLES] as Example[]) || []}
                  onChange={(examples) => onUpdateClass({ [X_AWS_IDP_EXAMPLES]: examples })}
                />
              )}

              {!isRuleSchema && (
                <PageTypesEditor
                  pageTypes={(selectedClass[X_AWS_IDP_PAGE_TYPES] as PageTypeEntry[]) || []}
                  onChange={(pageTypes) => onUpdateClass({ [X_AWS_IDP_PAGE_TYPES]: pageTypes.length > 0 ? pageTypes : undefined })}
                />
              )}

              <FormField
                label={intl.formatMessage(inspectorMessages.documentNameRegexLabel)}
                description={intl.formatMessage(
                  isRuleSchema ? inspectorMessages.documentNameRegexHelpPolicy : inspectorMessages.documentNameRegexHelpDocument,
                )}
              >
                <Input
                  readOnly={readOnly}
                  value={(selectedClass[X_AWS_IDP_DOCUMENT_NAME_REGEX] as string) || ''}
                  onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_DOCUMENT_NAME_REGEX]: detail.value || undefined })}
                  placeholder={intl.formatMessage(
                    isRuleSchema
                      ? inspectorMessages.documentNameRegexPlaceholderPolicy
                      : inspectorMessages.documentNameRegexPlaceholderDocument,
                  )}
                />
              </FormField>

              <FormField
                label={intl.formatMessage(inspectorMessages.pageContentRegexLabel)}
                description={intl.formatMessage(
                  isRuleSchema ? inspectorMessages.pageContentRegexHelpPolicy : inspectorMessages.pageContentRegexHelpDocument,
                )}
              >
                <Input
                  readOnly={readOnly}
                  value={(selectedClass[X_AWS_IDP_PAGE_CONTENT_REGEX] as string) || ''}
                  onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_PAGE_CONTENT_REGEX]: detail.value || undefined })}
                  placeholder={intl.formatMessage(
                    isRuleSchema
                      ? inspectorMessages.pageContentRegexPlaceholderPolicy
                      : inspectorMessages.pageContentRegexPlaceholderDocument,
                  )}
                />
              </FormField>

              {/* Keyed on the class so the pending-mode state below cannot leak across a
                  class switch: without it, selecting Designate on class A (2 candidate
                  arrays, so nothing is written yet) and then selecting class B would
                  show B in Designate mode with a picker it never asked for. */}
              {!isRuleSchema && (
                <MultiInstanceModeField key={selectedClass.id} selectedClass={selectedClass} onUpdateClass={onUpdateClass} />
              )}

              {!isRuleSchema && (
                <>
                  <FormField
                    label={intl.formatMessage(inspectorMessages.excludeLabel)}
                    description={intl.formatMessage(messages.excludeDescription)}
                  >
                    <Checkbox
                      readOnly={readOnly}
                      checked={Boolean(selectedClass[X_AWS_IDP_EXCLUDE_FROM_PROCESSING])}
                      onChange={({ detail }) =>
                        onUpdateClass({
                          [X_AWS_IDP_EXCLUDE_FROM_PROCESSING]: detail.checked || undefined,
                        })
                      }
                    >
                      {intl.formatMessage(inspectorMessages.excludeCheckbox)}
                    </Checkbox>
                  </FormField>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.exclusionReasonLabel)}
                    description={intl.formatMessage(inspectorMessages.exclusionReasonHelp)}
                  >
                    <Input
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXCLUSION_REASON] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXCLUSION_REASON]: detail.value || undefined })}
                      placeholder={intl.formatMessage(inspectorMessages.exclusionReasonPlaceholder)}
                      disabled={!selectedClass[X_AWS_IDP_EXCLUDE_FROM_PROCESSING]}
                    />
                  </FormField>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.extractionModelLabel)}
                    description={intl.formatMessage(inspectorMessages.extractionModelHelp)}
                    constraintText={overrideConstraint(X_AWS_IDP_EXTRACTION_MODEL)}
                    warningText={overrideWarning(X_AWS_IDP_EXTRACTION_MODEL, selectedClass[X_AWS_IDP_EXTRACTION_MODEL])}
                  >
                    <Select
                      readOnly={readOnly}
                      selectedOption={
                        (selectedClass[X_AWS_IDP_EXTRACTION_MODEL] as string)
                          ? {
                              label: selectedClass[X_AWS_IDP_EXTRACTION_MODEL] as string,
                              value: selectedClass[X_AWS_IDP_EXTRACTION_MODEL] as string,
                            }
                          : { label: intl.formatMessage(MODEL_OVERRIDE_DEFAULT_LABEL), value: '' }
                      }
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXTRACTION_MODEL]: detail.selectedOption.value || undefined })}
                      options={overrideOptions(X_AWS_IDP_EXTRACTION_MODEL)}
                      filteringType="auto"
                      placeholder={intl.formatMessage(inspectorMessages.extractionModelPlaceholder)}
                    />
                  </FormField>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.escalationModelLabel)}
                    description={intl.formatMessage(inspectorMessages.escalationModelHelp)}
                    constraintText={overrideConstraint(X_AWS_IDP_EXTRACTION_ESCALATION_MODEL)}
                    warningText={overrideWarning(
                      X_AWS_IDP_EXTRACTION_ESCALATION_MODEL,
                      selectedClass[X_AWS_IDP_EXTRACTION_ESCALATION_MODEL],
                    )}
                  >
                    <Select
                      readOnly={readOnly}
                      selectedOption={
                        (selectedClass[X_AWS_IDP_EXTRACTION_ESCALATION_MODEL] as string)
                          ? {
                              label: selectedClass[X_AWS_IDP_EXTRACTION_ESCALATION_MODEL] as string,
                              value: selectedClass[X_AWS_IDP_EXTRACTION_ESCALATION_MODEL] as string,
                            }
                          : { label: intl.formatMessage(MODEL_OVERRIDE_DEFAULT_LABEL), value: '' }
                      }
                      onChange={({ detail }) =>
                        onUpdateClass({ [X_AWS_IDP_EXTRACTION_ESCALATION_MODEL]: detail.selectedOption.value || undefined })
                      }
                      options={overrideOptions(X_AWS_IDP_EXTRACTION_ESCALATION_MODEL)}
                      filteringType="auto"
                      placeholder={intl.formatMessage(inspectorMessages.escalationModelPlaceholder)}
                    />
                  </FormField>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.systemPromptLabel)}
                    description={intl.formatMessage(inspectorMessages.systemPromptHelp)}
                  >
                    <Textarea
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT]: detail.value || undefined })}
                      placeholder={intl.formatMessage(inspectorMessages.promptPlaceholder)}
                      rows={4}
                    />
                  </FormField>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.taskPromptLabel)}
                    description={intl.formatMessage(inspectorMessages.taskPromptHelp)}
                  >
                    <Textarea
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXTRACTION_TASK_PROMPT] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXTRACTION_TASK_PROMPT]: detail.value || undefined })}
                      placeholder={intl.formatMessage(inspectorMessages.promptPlaceholder)}
                      rows={8}
                    />
                  </FormField>

                  <Header {...({ variant: 'h5' } as Record<string, unknown>)}>
                    {intl.formatMessage(inspectorMessages.evaluationConfigHeader)}
                  </Header>

                  <FormField
                    label={intl.formatMessage(inspectorMessages.overallMatchLabel)}
                    description={intl.formatMessage(inspectorMessages.overallMatchHelp)}
                  >
                    <Input
                      readOnly={readOnly}
                      type="number"
                      {...({ step: '0.01', min: '0', max: '1' } as Record<string, unknown>)}
                      value={(selectedClass[X_AWS_IDP_EVALUATION_MATCH_THRESHOLD] as number)?.toString() || '0.8'}
                      onChange={({ detail }) => {
                        const value = detail.value ? parseFloat(detail.value) : 0.8;
                        if (value >= 0 && value <= 1) {
                          onUpdateClass({
                            [X_AWS_IDP_EVALUATION_MATCH_THRESHOLD]: value,
                          });
                        }
                      }}
                      placeholder="0.8"
                    />
                  </FormField>
                </>
              )}
            </>
          )}

          {usedIn.length > 0 && (
            <FormField
              label={intl.formatMessage(inspectorMessages.usedInLabel)}
              description={intl.formatMessage(inspectorMessages.usedInHelp, { count: usedIn.length })}
            >
              <SpaceBetween size="xs">
                {usedIn.map((usage) => (
                  <Button
                    key={`${usage.classId}-${usage.attributeName}`}
                    variant="inline-link"
                    iconName="external"
                    onClick={() => {
                      if (onNavigateToAttribute) {
                        onNavigateToAttribute(usage.classId, usage.attributeName);
                      } else if (onNavigateToClass) {
                        onNavigateToClass(usage.classId);
                      }
                    }}
                  >
                    {usage.className}.{usage.attributeName} ({usage.type === 'array' ? `${selectedClass.name}[]` : selectedClass.name})
                  </Button>
                ))}
              </SpaceBetween>
            </FormField>
          )}
        </SpaceBetween>
      </Box>
    );
  }

  if (!selectedAttribute || !selectedAttributeName) {
    return (
      <Box textAlign="center" padding="xxl">
        <Header variant="h3">{intl.formatMessage(inspectorMessages.noSelectionHeader)}</Header>
        <p>{intl.formatMessage(inspectorMessages.noSelectionBody)}</p>
      </Box>
    );
  }

  const handleRenameSubmit = (): void => {
    const trimmed = attributeLabel.trim();
    if (!trimmed || trimmed === selectedAttributeName) {
      setAttributeLabel(selectedAttributeName || '');
      return;
    }

    if (onRenameAttribute && !onRenameAttribute(trimmed)) {
      setAttributeLabel(selectedAttributeName || '');
    }
  };

  // References inside this attribute that nothing resolves (`unresolvedRefs`). A dangling
  // local one also blocks Save, through the validation; this says where it is.
  const attributePointer = `/attributes/properties/${selectedAttributeName.replace(/~/g, '~0').replace(/\//g, '~1')}`;
  const unresolvedHere = [
    ...new Set(
      unresolvedRefs(selectedClass, availableClasses ?? [])
        .filter((r) => r.path === attributePointer || r.path.startsWith(`${attributePointer}/`))
        .map((r) => r.ref),
    ),
  ];

  return (
    <Box>
      <Header variant="h3">
        {isRuleSchema
          ? intl.formatMessage(inspectorMessages.ruleProperties)
          : intl.formatMessage(inspectorMessages.propertyInspector, { name: selectedAttributeName })}
      </Header>
      <SpaceBetween size="m">
        {unresolvedHere.length > 0 && (
          <Alert type="warning">
            {intl.formatMessage(messages.unresolvedRef, { refs: unresolvedHere.join(', '), count: unresolvedHere.length })}
          </Alert>
        )}
        <FormField label={intl.formatMessage(isRuleSchema ? inspectorMessages.ruleNameLabel : inspectorMessages.attributeNameLabel)}>
          <Input
            readOnly={readOnly}
            value={attributeLabel}
            onChange={({ detail }) => setAttributeLabel(detail.value)}
            onBlur={handleRenameSubmit}
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            onKeyDown={(event: any) => {
              if (event.key === 'Enter') {
                event.preventDefault();
                handleRenameSubmit();
              }
            }}
          />
        </FormField>

        <Checkbox readOnly={readOnly} checked={isRequired} onChange={({ detail }) => onToggleRequired(detail.checked)}>
          {intl.formatMessage(inspectorMessages.requiredField)}
        </Checkbox>

        <FormField
          label={intl.formatMessage(isRuleSchema ? inspectorMessages.ruleTypeLabel : inspectorMessages.typeLabel)}
          description={intl.formatMessage(isRuleSchema ? inspectorMessages.ruleTypeHelp : inspectorMessages.typeHelp)}
        >
          <Select
            readOnly={readOnly}
            selectedOption={
              typeOptions.find((opt) => opt.value === selectedAttribute.type) ||
              // If no type but has $ref, assume it's an object reference
              (selectedAttribute.$ref ? typeOptions.find((opt) => opt.value === 'object') : null) ||
              null
            }
            onChange={({ detail }) => {
              // When changing type, remove $ref if it exists (it's incompatible with inline type)
              const updates: Record<string, unknown> = { type: detail.selectedOption.value };
              if (selectedAttribute.$ref) {
                updates.$ref = undefined;
              }
              // A row key belongs to a list; leaving it on another type would block Save
              // with no Row key field shown to remove it.
              if (detail.selectedOption.value !== 'array' && selectedAttribute[X_AWS_IDP_ROW_KEY] !== undefined) {
                updates[X_AWS_IDP_ROW_KEY] = undefined;
              }
              onUpdate(updates);
            }}
            options={typeOptions}
          />
        </FormField>

        {(selectedAttribute.type === 'object' || selectedAttribute.$ref) &&
          availableClasses &&
          availableClasses.length > 0 &&
          !isRuleSchema && (
            <>
              <FormField
                label={intl.formatMessage(inspectorMessages.refClassLabel)}
                description={intl.formatMessage(inspectorMessages.refClassHelp)}
              >
                <SpaceBetween size="xs">
                  <Select
                    readOnly={readOnly}
                    selectedOption={
                      selectedAttribute.$ref
                        ? {
                            label: selectedAttribute.$ref.replace('#/$defs/', ''),
                            value: selectedAttribute.$ref,
                          }
                        : null
                    }
                    onChange={({ detail }) => {
                      if (detail.selectedOption.value) {
                        // One shared shape for "this attribute references a class", so that
                        // picking a class here and picking one in the Add Attribute modal
                        // produce the same JSON (#957). `type` goes with the inline-object
                        // keywords, because the referenced `$defs` entry declares the type.
                        // The helper clears them by explicit `undefined`, which is what
                        // `updateAttribute` treats as "delete this key" — deleting them from
                        // a copy of the attribute instead left `properties` and `required`
                        // in place underneath the new `$ref`.
                        onUpdate(refAttributeUpdates(detail.selectedOption.value));
                      } else {
                        // Dropping the reference leaves the attribute with nothing declaring
                        // its type, so it goes back to being an inline object.
                        onUpdate({ $ref: undefined, type: selectedAttribute.type || 'object' });
                      }
                    }}
                    options={[
                      { label: intl.formatMessage(inspectorMessages.refClassNone), value: '' },
                      ...availableClasses.map((cls) => ({
                        label: cls.name,
                        value: `#/$defs/${cls.name}`,
                      })),
                    ]}
                    placeholder={intl.formatMessage(inspectorMessages.refClassPlaceholder)}
                  />
                  {selectedAttribute.$ref && (onNavigateToClass || onNavigateToAttribute) && (
                    <Button
                      iconName="external"
                      onClick={() => {
                        const className = selectedAttribute.$ref!.replace('#/$defs/', '');
                        const referencedClass = availableClasses.find((cls) => cls.name === className);
                        if (referencedClass) {
                          if (onNavigateToAttribute) {
                            onNavigateToAttribute(referencedClass.id, null);
                          } else if (onNavigateToClass) {
                            onNavigateToClass(referencedClass.id);
                          }
                        }
                      }}
                    >
                      {intl.formatMessage(inspectorMessages.goToClass, { name: selectedAttribute.$ref.replace('#/$defs/', '') })}
                    </Button>
                  )}
                </SpaceBetween>
              </FormField>

              {!selectedAttribute.$ref && <ObjectConstraints attribute={selectedAttribute} onUpdate={onUpdate} />}
            </>
          )}

        {selectedAttribute.type === 'array' && availableClasses && availableClasses.length > 0 && (
          <>
            <FormField
              label={intl.formatMessage(inspectorMessages.arrayItemTypeLabel)}
              description={intl.formatMessage(inspectorMessages.arrayItemTypeHelp)}
            >
              <SpaceBetween size="xs">
                <Select
                  readOnly={readOnly}
                  selectedOption={
                    selectedAttribute.items?.$ref
                      ? {
                          label: selectedAttribute.items.$ref.replace('#/$defs/', ''),
                          value: selectedAttribute.items.$ref,
                        }
                      : {
                          label: intl.formatMessage(inspectorMessages.arrayItemSimple, {
                            type: selectedAttribute.items?.type || TYPE_STRING,
                          }),
                          value: 'simple',
                        }
                  }
                  onChange={({ detail }) => {
                    if (detail.selectedOption.value === 'simple') {
                      onUpdate({ items: { type: 'string' } });
                    } else {
                      onUpdate({ items: refNode(detail.selectedOption.value as string) });
                    }
                  }}
                  options={[
                    { label: intl.formatMessage(inspectorMessages.arrayItemSimple, { type: TYPE_STRING }), value: 'simple' },
                    ...availableClasses.map((cls) => ({
                      label: intl.formatMessage(inspectorMessages.arrayItemClass, { name: cls.name }),
                      value: `#/$defs/${cls.name}`,
                    })),
                  ]}
                />
                {selectedAttribute.items?.$ref && (onNavigateToClass || onNavigateToAttribute) && (
                  <Button
                    iconName="external"
                    onClick={() => {
                      const className = selectedAttribute.items!.$ref!.replace('#/$defs/', '');
                      const referencedClass = availableClasses.find((cls) => cls.name === className);
                      if (referencedClass) {
                        if (onNavigateToAttribute) {
                          onNavigateToAttribute(referencedClass.id, null);
                        } else if (onNavigateToClass) {
                          onNavigateToClass(referencedClass.id);
                        }
                      }
                    }}
                  >
                    {intl.formatMessage(inspectorMessages.goToClass, { name: selectedAttribute.items.$ref.replace('#/$defs/', '') })}
                  </Button>
                )}
              </SpaceBetween>
            </FormField>

            <ArrayConstraints attribute={selectedAttribute} onUpdate={onUpdate} availableClasses={availableClasses} />
            {!!selectedClass?.[X_AWS_IDP_DOCUMENT_TYPE] && (
              <RowKeyField
                attribute={selectedAttribute}
                availableClasses={availableClasses}
                selectedClass={selectedClass}
                onUpdate={onUpdate}
              />
            )}
          </>
        )}

        {/* A stored row key the block above does not show (not a document class, no
            classes to reference, or not a list) is still shown, so the key the save
            check reports can always be removed where it is reported. */}
        {storedRowKey(selectedAttribute).length > 0 &&
          !(
            selectedAttribute.type === 'array' &&
            availableClasses &&
            availableClasses.length > 0 &&
            !!selectedClass?.[X_AWS_IDP_DOCUMENT_TYPE]
          ) && (
            <RowKeyField
              attribute={selectedAttribute}
              availableClasses={availableClasses || []}
              selectedClass={selectedClass}
              onUpdate={onUpdate}
            />
          )}

        {isRuleSchema && (
          <FormField
            label={intl.formatMessage(inspectorMessages.descriptionLabel)}
            description={intl.formatMessage(inspectorMessages.ruleDescriptionHelp)}
          >
            <Textarea
              readOnly={readOnly}
              value={selectedAttribute.description || ''}
              onChange={({ detail }) => onUpdate({ description: detail.value || undefined })}
              rows={3}
              placeholder={intl.formatMessage(inspectorMessages.ruleDescriptionPlaceholder)}
            />
          </FormField>
        )}

        {isRuleSchema &&
          selectedAttributeName &&
          (() => {
            const flag = specificityFlag(
              specificityFinding,
              selectedAttributeName,
              selectedAttribute.description,
              selectedAttribute[X_AWS_IDP_SPECIFICITY_REVIEWED],
            );
            if (flag === 'reviewed') {
              return <StatusIndicator type="success">{intl.formatMessage(specificityMessages.reviewed)}</StatusIndicator>;
            }
            if (flag !== 'flagged' || !specificityFinding) return null;
            return (
              <Alert
                type="warning"
                header={intl.formatMessage(specificityMessages.alertHeader)}
                action={
                  readOnly ? undefined : (
                    <Button
                      onClick={() =>
                        onUpdate({
                          [X_AWS_IDP_SPECIFICITY_REVIEWED]: reviewedMark(selectedAttributeName, selectedAttribute.description),
                        })
                      }
                    >
                      {intl.formatMessage(specificityMessages.markReviewed)}
                    </Button>
                  )
                }
              >
                <SpaceBetween size="xs">
                  <Box>{intl.formatMessage(specificityMessages.alertBody)}</Box>
                  <Box>
                    <strong>{intl.formatMessage(specificityMessages.triggerLabel)}</strong>
                    <ul>
                      {specificityFinding.triggers.map((trigger) => (
                        <li key={`${trigger.kind}-${trigger.text}`}>{trigger.text}</li>
                      ))}
                    </ul>
                  </Box>
                </SpaceBetween>
              </Alert>
            );
          })()}

        {isRuleSchema && (
          <FormField
            label={intl.formatMessage(inspectorMessages.validationEngineLabel)}
            description={intl.formatMessage(inspectorMessages.validationEngineHelp)}
          >
            <Select
              readOnly={readOnly}
              selectedOption={(() => {
                const currentValue = selectedAttribute[X_AWS_IDP_VALIDATION_ENGINE] as string | undefined;
                // If value exists and is valid, use it
                const validOption = validationEngineOptions.find((opt) => opt.value === currentValue);
                if (validOption) {
                  return validOption;
                }
                // Default display: "Semantic (LLM)" when field is absent or invalid
                return validationEngineOptions[0];
              })()}
              onChange={({ detail }) => {
                onUpdate({ [X_AWS_IDP_VALIDATION_ENGINE]: detail.selectedOption.value });
              }}
              options={validationEngineOptions}
            />
          </FormField>
        )}

        {isRuleSchema && (
          <FormField
            label={intl.formatMessage(inspectorMessages.ruleIdLabel)}
            description={intl.formatMessage(inspectorMessages.ruleIdHelp)}
          >
            <Input
              readOnly={readOnly}
              value={(selectedAttribute[X_AWS_IDP_RULE_ID] as string) || ''}
              onChange={({ detail }) => {
                onUpdate({ [X_AWS_IDP_RULE_ID]: detail.value || undefined });
              }}
              placeholder={intl.formatMessage(inspectorMessages.ruleIdPlaceholder)}
            />
          </FormField>
        )}

        {isRuleSchema && selectedAttribute[X_AWS_IDP_VALIDATION_ENGINE] === 'z3' && (
          <RuleJsonSection key={selectedAttributeName} selectedAttribute={selectedAttribute} onUpdate={onUpdate} />
        )}

        {!isRuleSchema && <MetadataFields attribute={selectedAttribute} onUpdate={onUpdate} availableClasses={availableClasses} />}

        {!isRuleSchema && <StringConstraints attribute={selectedAttribute} onUpdate={onUpdate} />}

        {!isRuleSchema && <NumberConstraints attribute={selectedAttribute} onUpdate={onUpdate} />}

        {!isRuleSchema && <ValueConstraints attribute={selectedAttribute} onUpdate={onUpdate} availableClasses={availableClasses} />}

        {!isRuleSchema &&
          (() => {
            const declaredPageTypes = (selectedClass?.[X_AWS_IDP_PAGE_TYPES] as PageTypeEntry[] | undefined) || [];
            if (declaredPageTypes.length === 0) {
              return null;
            }
            const selectedSourcePages = (selectedAttribute[X_AWS_IDP_SOURCE_PAGE_TYPES] as string[] | undefined) || [];
            const options = declaredPageTypes
              .filter((pt) => pt.name)
              .map((pt) => ({
                label: pt.name,
                value: pt.name,
                description: pt.description || undefined,
              }));
            return (
              <>
                <Header {...({ variant: 'h4' } as Record<string, unknown>)}>
                  {intl.formatMessage(inspectorMessages.missingPageHeader)}
                </Header>
                <FormField
                  label={intl.formatMessage(inspectorMessages.sourcePageTypesLabel)}
                  description={intl.formatMessage(inspectorMessages.sourcePageTypesHelp)}
                >
                  <Multiselect
                    readOnly={readOnly}
                    selectedOptions={options.filter((opt) => selectedSourcePages.includes(opt.value))}
                    onChange={({ detail }) => {
                      const values = detail.selectedOptions.map((opt) => opt.value).filter((v): v is string => Boolean(v));
                      onUpdate({
                        [X_AWS_IDP_SOURCE_PAGE_TYPES]: values.length > 0 ? values : undefined,
                      });
                    }}
                    options={options}
                    placeholder={intl.formatMessage(inspectorMessages.sourcePageTypesPlaceholder)}
                    empty={intl.formatMessage(inspectorMessages.sourcePageTypesEmpty)}
                  />
                </FormField>
              </>
            );
          })()}

        {!isRuleSchema && (
          <>
            <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(inspectorMessages.assessmentHeader)}</Header>

            <FormField
              label={intl.formatMessage(inspectorMessages.confidenceLabel)}
              description={intl.formatMessage(inspectorMessages.confidenceHelp)}
            >
              <Input
                readOnly={readOnly}
                type="number"
                {...({ step: '0.01', min: '0', max: '1' } as Record<string, unknown>)}
                value={(selectedAttribute[X_AWS_IDP_CONFIDENCE_THRESHOLD] as number)?.toString() || ''}
                onChange={({ detail }) =>
                  onUpdate({
                    [X_AWS_IDP_CONFIDENCE_THRESHOLD]: detail.value ? parseFloat(detail.value) : undefined,
                  })
                }
                placeholder={intl.formatMessage(inspectorMessages.confidencePlaceholder)}
              />
            </FormField>

            <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(inspectorMessages.baselineHeader)}</Header>
          </>
        )}

        {!isRuleSchema &&
          (() => {
            // Detect if this is a structured array (List[Object])
            // Must check BOTH inline objects AND $ref to classes (matches backend logic)
            const isStructuredArray = isStructuredArrayAttribute(selectedAttribute);

            // Filter available methods by the property's type, resolving a bare
            // `$ref` to its target first (#906) and never returning an empty list.
            const availableMethods = localizeOptions(intl, availableEvaluationMethods(selectedAttribute, availableClasses));

            const currentMethod = selectedAttribute[X_AWS_IDP_EVALUATION_METHOD] as string | undefined;

            return (
              <>
                <FormField
                  label={intl.formatMessage(inspectorMessages.evaluationMethodLabel)}
                  description={intl.formatMessage(inspectorMessages.evaluationMethodHelp)}
                >
                  <Select
                    readOnly={readOnly}
                    selectedOption={availableMethods.find((opt) => opt.value === currentMethod) || null}
                    onChange={({ detail }) => {
                      const method = detail.selectedOption.value ?? '';
                      const updates: Record<string, unknown> = {
                        [X_AWS_IDP_EVALUATION_METHOD]: method,
                      };

                      // Auto-set appropriate threshold based on field type
                      if (isStructuredArray) {
                        // For structured arrays, use match_threshold
                        if ((EVALUATION_MATCH_THRESHOLD_DEFAULTS as Record<string, number>)[method]) {
                          updates[X_AWS_IDP_EVALUATION_MATCH_THRESHOLD] = (EVALUATION_MATCH_THRESHOLD_DEFAULTS as Record<string, number>)[
                            method
                          ];
                        }
                        // Clear regular threshold if present
                        updates[X_AWS_IDP_EVALUATION_THRESHOLD] = undefined;
                      } else {
                        // For regular fields, use threshold
                        if ((EVALUATION_THRESHOLD_DEFAULTS as Record<string, number>)[method]) {
                          updates[X_AWS_IDP_EVALUATION_THRESHOLD] = (EVALUATION_THRESHOLD_DEFAULTS as Record<string, number>)[method];
                        }
                        // Clear match_threshold if present
                        updates[X_AWS_IDP_EVALUATION_MATCH_THRESHOLD] = undefined;
                      }

                      onUpdate(updates);
                    }}
                    options={availableMethods}
                    placeholder={intl.formatMessage(inspectorMessages.evaluationMethodPlaceholder)}
                  />
                </FormField>

                {/* Show match-threshold for structured arrays */}
                {isStructuredArray && currentMethod && METHODS_REQUIRING_MATCH_THRESHOLD.includes(currentMethod) && (
                  <FormField
                    label={intl.formatMessage(inspectorMessages.matchThresholdLabel)}
                    description={intl.formatMessage(inspectorMessages.matchThresholdHelp)}
                  >
                    <Input
                      readOnly={readOnly}
                      type="number"
                      {...({ step: '0.01', min: '0', max: '1' } as Record<string, unknown>)}
                      value={(selectedAttribute[X_AWS_IDP_EVALUATION_MATCH_THRESHOLD] as number)?.toString() || ''}
                      onChange={({ detail }) =>
                        onUpdate({
                          [X_AWS_IDP_EVALUATION_MATCH_THRESHOLD]: detail.value ? parseFloat(detail.value) : undefined,
                        })
                      }
                      placeholder={intl.formatMessage(inspectorMessages.defaultValue, {
                        value: `${(EVALUATION_MATCH_THRESHOLD_DEFAULTS as Record<string, number>)[currentMethod] || '0.8'}`,
                      })}
                    />
                  </FormField>
                )}

                {/* Show threshold for non-array fields */}
                {!isStructuredArray && currentMethod && METHODS_REQUIRING_THRESHOLD.includes(currentMethod) && (
                  <FormField
                    label={intl.formatMessage(inspectorMessages.evaluationThresholdLabel)}
                    description={intl.formatMessage(inspectorMessages.evaluationThresholdHelp)}
                  >
                    <Input
                      readOnly={readOnly}
                      type="number"
                      {...({ step: '0.01', min: '0', max: '1' } as Record<string, unknown>)}
                      value={(selectedAttribute[X_AWS_IDP_EVALUATION_THRESHOLD] as number)?.toString() || ''}
                      onChange={({ detail }) =>
                        onUpdate({
                          [X_AWS_IDP_EVALUATION_THRESHOLD]: detail.value ? parseFloat(detail.value) : undefined,
                        })
                      }
                      placeholder={intl.formatMessage(inspectorMessages.defaultValue, {
                        value: `${(EVALUATION_THRESHOLD_DEFAULTS as Record<string, number>)[currentMethod] || ''}`,
                      })}
                    />
                  </FormField>
                )}

                {/* Show weight for non-array fields */}
                {!isStructuredArray && (
                  <FormField
                    label={intl.formatMessage(inspectorMessages.evaluationWeightLabel)}
                    description={intl.formatMessage(inspectorMessages.evaluationWeightHelp)}
                  >
                    <Input
                      readOnly={readOnly}
                      type="number"
                      {...({ step: '0.1', min: '0.1' } as Record<string, unknown>)}
                      value={(selectedAttribute[X_AWS_IDP_EVALUATION_WEIGHT] as number)?.toString() || '1.0'}
                      onChange={({ detail }) => {
                        const value = detail.value ? parseFloat(detail.value) : 1.0;
                        // Validate minimum
                        if (value >= 0.1) {
                          onUpdate({
                            [X_AWS_IDP_EVALUATION_WEIGHT]: value,
                          });
                        }
                      }}
                      placeholder="1.0"
                    />
                  </FormField>
                )}

                {/* Info alert for structured arrays */}
                {isStructuredArray && currentMethod === EVALUATION_METHOD_HUNGARIAN && (
                  <Alert type="info">
                    <strong>{intl.formatMessage(inspectorMessages.hungarianTitle)}</strong>
                    <br />
                    {intl.formatMessage(inspectorMessages.hungarianNote)}
                  </Alert>
                )}
              </>
            );
          })()}
      </SpaceBetween>
    </Box>
  );
};

// Memoize the component to prevent re-renders when props haven't changed
export default React.memo(SchemaInspector);
