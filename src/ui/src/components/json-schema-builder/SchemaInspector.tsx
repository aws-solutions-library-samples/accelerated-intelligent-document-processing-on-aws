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
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import useUserRole from '../../hooks/use-user-role';
import { describeApiError } from '../../hooks/utils/graphql-error';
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
  const [generateError, setGenerateError] = useState<string | null>(null);
  const [isEditing, setIsEditing] = useState(false);
  const [editValue, setEditValue] = useState('');

  const existingRuleJson = selectedAttribute[X_AWS_IDP_RULE_JSON] as Record<string, unknown> | undefined;
  const ruleDescription = (selectedAttribute.description as string) || '';

  const handleGenerate = async () => {
    if (!ruleDescription.trim()) {
      setGenerateError('Rule description is required. Add a description first.');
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
        setGenerateError(response?.error?.message || 'Failed to generate RuleJSON');
      }
    } catch (err: unknown) {
      setGenerateError(describeApiError(err, ruleJsonMessages.generateAction, intl));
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
      setGenerateError('Invalid JSON. Please fix syntax errors before saving.');
    }
  };

  return (
    <SpaceBetween size="s">
      <FormField
        label="RuleJSON (Symbolic Z3)"
        description="SMT-LIB constraints generated from the rule description. Required for Z3 validation."
      >
        {existingRuleJson ? (
          <SpaceBetween size="xs">
            <StatusIndicator type="success">RuleJSON configured</StatusIndicator>
            {readOnly ? null : !isEditing ? (
              <SpaceBetween size="xs" direction="horizontal">
                {canWrite && (
                  <Button onClick={handleGenerate} loading={isGenerating} iconName="refresh">
                    Regenerate
                  </Button>
                )}
                <Button
                  onClick={() => {
                    setEditValue(JSON.stringify(existingRuleJson, null, 2));
                    setIsEditing(true);
                  }}
                  iconName="edit"
                >
                  Edit
                </Button>
                <Button onClick={() => onUpdate({ [X_AWS_IDP_RULE_JSON]: undefined })} variant="link">
                  Remove
                </Button>
              </SpaceBetween>
            ) : (
              <SpaceBetween size="xs">
                <Textarea readOnly={readOnly} value={editValue} onChange={({ detail }) => setEditValue(detail.value)} rows={12} />
                <SpaceBetween size="xs" direction="horizontal">
                  <Button onClick={handleSaveEdit} variant="primary">
                    Save
                  </Button>
                  <Button onClick={() => setIsEditing(false)}>Cancel</Button>
                </SpaceBetween>
              </SpaceBetween>
            )}
            {(readOnly || !isEditing) && <Textarea value={JSON.stringify(existingRuleJson, null, 2)} readOnly rows={8} />}
          </SpaceBetween>
        ) : !canWrite || readOnly ? (
          <Box color="text-status-inactive">{intl.formatMessage(ruleJsonMessages.notConfigured)}</Box>
        ) : (
          <SpaceBetween size="xs">
            <div title="Translates the natural language rule description into formal SMT-LIB constraints that the Z3 solver uses for deterministic validation">
              <Button onClick={handleGenerate} loading={isGenerating} variant="primary" iconName="gen-ai">
                Generate RuleJSON
              </Button>
            </div>
            {isGenerating && (
              <Box>
                <Spinner /> Translating rule to SMT-LIB constraints...
              </Box>
            )}
          </SpaceBetween>
        )}
      </FormField>
      {generateError && <Alert type="error">{generateError}</Alert>}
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
  const designationError = designated ? designationProblem(selectedClass, designated) : null;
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
      ? [{ label: designationError ? `${designated} (not an array of objects)` : designated, value: designated }]
      : []),
  ];

  return (
    <FormField
      label="Records per section"
      description="How many separate records of this class can end up in one section? Sections are split by CLASS, so several records of the SAME class can land together — and then a single-record schema returns only the first."
    >
      <SpaceBetween size="xs">
        <RadioGroup
          readOnly={readOnly}
          value={mode}
          onChange={({ detail }) => selectMode(detail.value)}
          items={[
            {
              value: MODE_ONE,
              label: 'One record',
              description: 'The normal case. Nothing changes.',
            },
            {
              value: MODE_DESIGNATE,
              label: 'Several — this class already lists them',
              description:
                arrayProps.length === 0
                  ? 'Unavailable: this class has no array-of-objects property to designate.'
                  : 'Your schema already has an array of records. Name it and the section reports how many it found. No change to extraction output.',
              disabled: arrayProps.length === 0 && !staleDesignation,
            },
            {
              value: MODE_SYNTHESIZE,
              label: 'Several — wrap my single-record class',
              description:
                'Your schema describes one record; extraction returns a list of them. Changes the output shape — evaluation baselines must be migrated.',
            },
          ]}
        />

        {/* "Designate, nothing chosen yet" has no schema representation, so an unset
            key saves as One record. The picker says so rather than discarding the
            intent silently — it cannot be a save-blocking error. */}
        {mode === MODE_DESIGNATE && (
          <FormField
            label="Record array"
            description="The top-level array-of-objects property that holds one entry per record."
            errorText={
              designationError ??
              (designated ? undefined : 'Select which array holds the records — until then this class saves as “One record”.')
            }
          >
            <Select
              readOnly={readOnly}
              selectedOption={designateOptions.find((o) => o.value === designated) || null}
              onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_INSTANCE_ARRAY]: detail.selectedOption.value || undefined })}
              options={designateOptions}
              placeholder="Select the record array"
            />
          </FormField>
        )}

        {mode === MODE_SYNTHESIZE && (
          <Alert type={collides || looksLikeAWrapper ? 'warning' : 'info'} header="Resulting shape">
            <SpaceBetween size="xxs">
              <Box variant="code">
                {`instances[ ] → ${selectedClass.name || 'Document'} → { ${propertyNames.slice(0, 4).join(', ') || 'your fields'}${
                  propertyNames.length > 4 ? ', …' : ''
                } }`}
              </Box>
              {collides ? (
                <Box variant="p">
                  This class already declares a top-level <strong>instances</strong> property, which the wrapper would shadow. Rename it
                  first — the configuration will be rejected on save.
                </Box>
              ) : looksLikeAWrapper ? (
                <Box variant="p">
                  This class&apos;s top level is nothing but the array <strong>{arrayProps[0]}</strong>, so it already looks like a packet
                  of records — you would get <strong>instances[i].{arrayProps[0]}[j]</strong>, one level too many. Choose{' '}
                  <strong>this class already lists them</strong> instead.
                </Box>
              ) : (
                <Box variant="p">
                  Each entry is one complete record with all of this class&apos;s fields. Evaluation baselines for this class must be
                  migrated to the same shape, or its accuracy will read as ~0.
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
  // Dynamic labels based on schema type
  const typeLabel = isRuleSchema ? 'policy' : 'document';
  const TypeLabel = isRuleSchema ? 'Policy' : 'Document';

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
        <Header variant="h3">{isRuleSchema ? 'Policy Class Properties' : `Class Inspector: ${selectedClass.name}`}</Header>
        <SpaceBetween size="m">
          <FormField
            label={`${TypeLabel} Type`}
            description={`${TypeLabel} types become top-level schemas. ${
              isRuleSchema ? 'Uncheck this for non-policy-type classes.' : 'Shared classes are reusable definitions.'
            }`}
          >
            <Checkbox
              readOnly={readOnly}
              checked={(selectedClass[X_AWS_IDP_DOCUMENT_TYPE] as boolean) || false}
              onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_DOCUMENT_TYPE]: detail.checked })}
            >
              This is a {typeLabel} type
            </Checkbox>
          </FormField>

          {selectedClass[X_AWS_IDP_DOCUMENT_TYPE] ? (
            <Alert type="info">
              <strong>{TypeLabel} Type</strong>
              <br />
              This class will be exported as a standalone JSON schema. Each {typeLabel} type schema will only include $defs for classes it
              actually references, keeping schemas minimal and focused.
            </Alert>
          ) : (
            !isRuleSchema && (
              <Alert type="info">
                <strong>Shared Class</strong>
                <br />
                This class is available to be referenced by {typeLabel} types and other classes. It will only appear in the $defs section of
                schemas that reference it.
              </Alert>
            )
          )}

          <FormField
            label={isRuleSchema ? 'Policy Class Description' : 'Class Description'}
            description="Describe the purpose of this class"
          >
            <Textarea
              readOnly={readOnly}
              value={selectedClass.description || ''}
              onChange={({ detail }) => onUpdateClass({ description: detail.value || undefined })}
              rows={3}
              placeholder="Describe what this class represents"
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
                label="Document Name Regex"
                description={
                  isRuleSchema
                    ? 'Pattern to match document ID/name. When matched, instantly classifies all pages as this type policy (single-class configs only). Use case-insensitive patterns like (?i).*(bank[_ -]?statement).*'
                    : `Pattern to match ${typeLabel} ID/name. When matched, instantly classifies all pages as this type (single-class configs only). Use case-insensitive patterns like (?i).*(invoice|bill).*`
                }
              >
                <Input
                  readOnly={readOnly}
                  value={(selectedClass[X_AWS_IDP_DOCUMENT_NAME_REGEX] as string) || ''}
                  onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_DOCUMENT_NAME_REGEX]: detail.value || undefined })}
                  placeholder={isRuleSchema ? 'e.g., (?i).*(bank[_ -]?statement).*' : 'e.g., (?i).*(invoice|bill).*'}
                />
              </FormField>

              <FormField
                label="Page Content Regex"
                description={
                  isRuleSchema
                    ? 'Pattern to match page text content. When matched, classifies the document as this policy. Use case-insensitive patterns like (?i)(statement\\s+period|account\\s+summary)'
                    : 'Pattern to match page text content. When matched during page-level classification, classifies the page as this type. Use case-insensitive patterns like (?i)(invoice\\s+number|amount\\s+due)'
                }
              >
                <Input
                  readOnly={readOnly}
                  value={(selectedClass[X_AWS_IDP_PAGE_CONTENT_REGEX] as string) || ''}
                  onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_PAGE_CONTENT_REGEX]: detail.value || undefined })}
                  placeholder={isRuleSchema ? 'e.g., (?i)(statement\\s+period)' : 'e.g., (?i)(invoice\\s+number|bill\\s+to)'}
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
                  <FormField label="Exclude from Processing (Optional)" description={intl.formatMessage(messages.excludeDescription)}>
                    <Checkbox
                      readOnly={readOnly}
                      checked={Boolean(selectedClass[X_AWS_IDP_EXCLUDE_FROM_PROCESSING])}
                      onChange={({ detail }) =>
                        onUpdateClass({
                          [X_AWS_IDP_EXCLUDE_FROM_PROCESSING]: detail.checked || undefined,
                        })
                      }
                    >
                      Skip downstream processing for this class
                    </Checkbox>
                  </FormField>

                  <FormField
                    label="Exclusion Reason (Optional)"
                    description='Short category shown in the UI Sections panel as a "Skipped: <reason>" badge and in the evaluation markdown report. Common values: "instructions", "legal", "cover-page", "boilerplate". Only used when "Exclude from Processing" is checked.'
                  >
                    <Input
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXCLUSION_REASON] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXCLUSION_REASON]: detail.value || undefined })}
                      placeholder="e.g., instructions"
                      disabled={!selectedClass[X_AWS_IDP_EXCLUDE_FROM_PROCESSING]}
                    />
                  </FormField>

                  <FormField
                    label="Extraction Model Override (Optional)"
                    description="Override the global extraction model for this class. When set, this model is used instead of the global extraction.model setting. Select empty to use the default."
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
                      placeholder="Select model override"
                    />
                  </FormField>

                  <FormField
                    label="Escalation Model Override (Optional)"
                    description="When Schema Validation is enabled with Fail Action 'escalate', failing fields for this class are re-extracted with this stronger model. Overrides the global extraction.agentic.validation.escalation_model. Select empty to use the global default."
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
                      placeholder="Select escalation model override"
                    />
                  </FormField>

                  <FormField
                    label="Extraction System Prompt Override (Optional)"
                    description="Override the global extraction system prompt for this class. When set, this prompt is used instead of the global extraction.system_prompt setting. Leave blank to use the default."
                  >
                    <Textarea
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT]: detail.value || undefined })}
                      placeholder="Use global default"
                      rows={4}
                    />
                  </FormField>

                  <FormField
                    label="Extraction Task Prompt Override (Optional)"
                    description="Override the global extraction task prompt for this class. Leave blank to use the default. Supports the same placeholders as the global task prompt: {DOCUMENT_CLASS}, {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}, {FEW_SHOT_EXAMPLES}, {DOCUMENT_TEXT}, {DOCUMENT_IMAGE}, and <<CACHEPOINT>>."
                  >
                    <Textarea
                      readOnly={readOnly}
                      value={(selectedClass[X_AWS_IDP_EXTRACTION_TASK_PROMPT] as string) || ''}
                      onChange={({ detail }) => onUpdateClass({ [X_AWS_IDP_EXTRACTION_TASK_PROMPT]: detail.value || undefined })}
                      placeholder="Use global default"
                      rows={8}
                    />
                  </FormField>

                  <Header {...({ variant: 'h5' } as Record<string, unknown>)}>Evaluation Configuration</Header>

                  <FormField
                    label="Overall Match Threshold"
                    description={`Minimum weighted score for ${typeLabel}-level baseline evaluation match (0-1)`}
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
              label="Used In"
              description={`This class is referenced by ${usedIn.length} attribute${usedIn.length > 1 ? 's' : ''}`}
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
        <Header variant="h3">No Selection</Header>
        <p>Select a class or attribute from the canvas to edit its properties</p>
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
      <Header variant="h3">{isRuleSchema ? 'Rule Properties' : `Property Inspector: ${selectedAttributeName}`}</Header>
      <SpaceBetween size="m">
        {unresolvedHere.length > 0 && (
          <Alert type="warning">
            {intl.formatMessage(messages.unresolvedRef, { refs: unresolvedHere.join(', '), count: unresolvedHere.length })}
          </Alert>
        )}
        <FormField label={isRuleSchema ? 'Rule Name' : 'Attribute Name'}>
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
          Required field
        </Checkbox>

        <FormField
          label={isRuleSchema ? 'Rule Output Data Type' : 'Type'}
          description={isRuleSchema ? 'The type of data this rule outputs' : 'JSON Schema type for this attribute'}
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
                label="Reference Existing Class (Optional)"
                description="Link to a reusable class definition instead of defining properties inline"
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
                      { label: 'None (inline properties)', value: '' },
                      ...availableClasses.map((cls) => ({
                        label: cls.name,
                        value: `#/$defs/${cls.name}`,
                      })),
                    ]}
                    placeholder="Select a class to reference"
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
                      Go to {selectedAttribute.$ref.replace('#/$defs/', '')} class
                    </Button>
                  )}
                </SpaceBetween>
              </FormField>

              {!selectedAttribute.$ref && <ObjectConstraints attribute={selectedAttribute} onUpdate={onUpdate} />}
            </>
          )}

        {selectedAttribute.type === 'array' && availableClasses && availableClasses.length > 0 && (
          <>
            <FormField label="Array Item Type" description="Define what each item in the array should be">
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
                          label: `Simple (${selectedAttribute.items?.type || 'string'})`,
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
                    { label: 'Simple (string)', value: 'simple' },
                    ...availableClasses.map((cls) => ({
                      label: `Class: ${cls.name}`,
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
                    Go to {selectedAttribute.items.$ref.replace('#/$defs/', '')} class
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
          <FormField label="Description" description="Describe what information this rule validates and provide specific instructions.">
            <Textarea
              readOnly={readOnly}
              value={selectedAttribute.description || ''}
              onChange={({ detail }) => onUpdate({ description: detail.value || undefined })}
              rows={3}
              placeholder="e.g., Validates that the patient consent form is properly signed"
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
          <FormField label="Validation Engine" description="Choose the engine for validating this rule">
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
          <FormField label="Rule ID" description="Unique identifier for this rule (e.g., coverage_income_ratio)">
            <Input
              readOnly={readOnly}
              value={(selectedAttribute[X_AWS_IDP_RULE_ID] as string) || ''}
              onChange={({ detail }) => {
                onUpdate({ [X_AWS_IDP_RULE_ID]: detail.value || undefined });
              }}
              placeholder="e.g., coverage_income_ratio"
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
                <Header {...({ variant: 'h4' } as Record<string, unknown>)}>Missing-Page Handling</Header>
                <FormField
                  label="Source Page Types (Optional)"
                  description="Page sub-types this property is sourced from. If none of the selected page types are present in a section, the property is treated as MISSING per extraction.missing_field_handling config (instead of being silently empty/BLANK)."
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
                    placeholder="Select page types where this field appears"
                    empty="No page types declared on the parent class"
                  />
                </FormField>
              </>
            );
          })()}

        {!isRuleSchema && (
          <>
            <Header {...({ variant: 'h4' } as Record<string, unknown>)}>Assessment Configuration</Header>

            <FormField
              label="Confidence Threshold"
              description="Minimum confidence score for extraction quality - triggers alert if below this threshold (0-1)"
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
                placeholder="e.g., 0.9"
              />
            </FormField>

            <Header {...({ variant: 'h4' } as Record<string, unknown>)}>Evaluation Configuration (Baseline Accuracy)</Header>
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
                <FormField label="Evaluation Method" description="Comparison algorithm for baseline accuracy assessment">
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
                    placeholder="Select evaluation method"
                  />
                </FormField>

                {/* Show match-threshold for structured arrays */}
                {isStructuredArray && currentMethod && METHODS_REQUIRING_MATCH_THRESHOLD.includes(currentMethod) && (
                  <FormField
                    label="Match Threshold"
                    description="Minimum score for matching items in the array (0-1). Stickler uses Hungarian algorithm to find optimal item pairing."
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
                      placeholder={`Default: ${(EVALUATION_MATCH_THRESHOLD_DEFAULTS as Record<string, number>)[currentMethod] || '0.8'}`}
                    />
                  </FormField>
                )}

                {/* Show threshold for non-array fields */}
                {!isStructuredArray && currentMethod && METHODS_REQUIRING_THRESHOLD.includes(currentMethod) && (
                  <FormField label="Evaluation Threshold" description="Minimum similarity score to consider a baseline match (0-1)">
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
                      placeholder={`Default: ${(EVALUATION_THRESHOLD_DEFAULTS as Record<string, number>)[currentMethod] || ''}`}
                    />
                  </FormField>
                )}

                {/* Show weight for non-array fields */}
                {!isStructuredArray && (
                  <FormField
                    label="Evaluation Weight"
                    description="Field importance for business criticality (1.0=normal, 2.0=critical, 0.5=optional)"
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
                    <strong>Hungarian Matching</strong>
                    <br />
                    Stickler uses the Hungarian algorithm to find the optimal pairing between expected and actual list items. The match
                    threshold you set applies to individual item comparisons.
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
