/**
 * JSON Schema and AWS IDP Extension Constants
 *
 * These constants match the backend lib/idp_common_pkg/idp_common/config/schema_constants.py
 * to ensure consistency between frontend and backend when building and processing document schemas.
 *
 * @see lib/idp_common_pkg/idp_common/config/schema_constants.py
 */

import { defineMessages, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';

/**
 * A drop-down option as the constants below declare it: the label (and description) is a
 * message descriptor, or a technical string shown as it is (a model id). Nothing here is
 * formatted at module scope: a component turns an option into a Cloudscape option with
 * `localizeOption(intl, option)` where it shows it.
 */
type OptionText = string | MessageDescriptor;

export type LocalizedOption<T extends { label: OptionText; description?: OptionText }> = Omit<T, 'label' | 'description'> & {
  label: string;
  description?: string;
};

/** The option with its label and description formatted for the UI's language; its other members are kept. */
export const localizeOption = <T extends { label: OptionText; description?: OptionText }>(
  intl: IntlShape,
  option: T,
): LocalizedOption<T> => {
  const { label, description, ...rest } = option;
  const text = (value: OptionText): string => (typeof value === 'string' ? value : intl.formatMessage(value));
  return { ...rest, label: text(label), ...(description === undefined ? {} : { description: text(description) }) };
};

/** The options of a list, formatted for the UI's language. */
export const localizeOptions = <T extends { label: OptionText; description?: OptionText }>(
  intl: IntlShape,
  options: ReadonlyArray<T>,
): LocalizedOption<T>[] => options.map((option) => localizeOption(intl, option));

// ============================================================================
// JSON Schema Standard Fields
// ============================================================================
export const SCHEMA_FIELD = '$schema';
export const ID_FIELD = '$id';
export const DEFS_FIELD = '$defs';
export const REF_FIELD = '$ref';

// ============================================================================
// JSON Schema Standard Property Names
// ============================================================================
export const SCHEMA_TYPE = 'type';
export const SCHEMA_PROPERTIES = 'properties';
export const SCHEMA_ITEMS = 'items';
export const SCHEMA_REQUIRED = 'required';
export const SCHEMA_DESCRIPTION = 'description';
export const SCHEMA_EXAMPLES = 'examples';

/**
 * Every keyword whose value is itself a subschema, or a list of subschemas.
 *
 * Anything that walks a property node has to descend through these, not just through
 * `items` and `properties`. A class referenced from any of them is as much part of the
 * schema's `$defs` as one referenced from a property, and a `$ref` that reaches `$defs`
 * without its target publishes a pointer resolving to nothing.
 *
 * The writer in the designer is the `contains` builder, via `ArrayConstraints`, which
 * points `contains` at a shared class. A schema loaded from a saved configuration can
 * carry `oneOf`/`anyOf`/`allOf`/`not` and `if`/`then`/`else` too, so those are covered:
 * the walk should not depend on which editors are wired up.
 */
export const SUBSCHEMA_KEYWORDS = [
  'items',
  'oneOf',
  'anyOf',
  'allOf',
  'not',
  'contains',
  'if',
  'then',
  'else',
  'prefixItems',
  'propertyNames',
  'additionalItems',
  'additionalProperties',
  'unevaluatedItems',
  'unevaluatedProperties',
] as const;

/**
 * Keywords whose value is a **map** of subschemas keyed by a name the author chose.
 *
 * They are listed apart from `SUBSCHEMA_KEYWORDS` because the walk must descend into the
 * map's *values*: treating the map itself as a subschema would read an author's property
 * name as a JSON Schema keyword, and would let `DESIGNER_ONLY_KEYS` delete a property
 * legitimately called `id` or `name`.
 */
export const SUBSCHEMA_MAP_KEYWORDS = ['properties', 'patternProperties', 'dependentSchemas'] as const;

/**
 * The designer's own bookkeeping fields. None is a JSON Schema keyword, so none belongs in
 * an exported schema.
 *
 * `id` and `name` are how the designer labels a node it holds in memory, and a `$defs`
 * body loaded from a saved schema can carry either — that one is reachable and tested.
 * `schemaId` is a React list key a composition editor allocated from a render-scoped
 * counter; the designer no longer has one, and it is still stripped because the
 * boundary should not depend on which editors are wired up.
 */
export const DESIGNER_ONLY_KEYS = ['id', 'name', 'schemaId'] as const;

/**
 * The keywords an **object** definition can carry. Anything else in a body implies some
 * other shape, so `type: "object"` must not be invented for it.
 *
 * Stated as an allow-list on purpose. A deny-list of "keywords that mean something other
 * than object" cannot be completed — `enum`, `const`, `items`, `contains`, `prefixItems`,
 * `pattern`, `format`, `minLength`, `multipleOf`, `minimum`, `uniqueItems` and more all
 * qualify — and every one it misses is a definition published with a type it contradicts:
 * an array or a string can never validate against `type: "object"`.
 *
 * Every keyword listed is object-applicable and cannot imply another type, so a typeless
 * body carrying only these still gets `object`, which is what keeps 113 of the 232 shipped
 * `$defs` entries — typeless, with properties — exporting exactly as they do today. `x-`
 * extensions are allowed by prefix for the same reason: they are type-agnostic.
 *
 * The list deliberately runs past `properties`/`required`/`description` to two further
 * groups: the object-only *constraints* (`minProperties`, `additionalProperties`,
 * `patternProperties` …) and the type-agnostic *annotations* (`title`, `default`, `$comment`
 * …). Stopping earlier would also be sound, but it would withdraw the `object` from a
 * typeless body like `{additionalProperties: false, properties: {…}}` or `{title: 'T',
 * properties: {…}}`, both of which have always been written out with one, and neither of
 * which says anything that contradicts it. Including them keeps the rule exactly as narrow as
 * its purpose: the only bodies that lose an invented type are the ones that were being given
 * a contradictory one.
 *
 * `useSchemaDesigner.shippedSchemas.test.ts` is what holds that balance in place, over the
 * real files rather than over reasoning about them.
 */
export const OBJECT_BODY_KEYWORDS = [
  'type',
  'properties',
  'required',
  // Object-only constraints: applicable to an object and meaningless on anything else, so
  // their presence is consistent with `object` rather than evidence against it.
  'minProperties',
  'maxProperties',
  'additionalProperties',
  'patternProperties',
  'propertyNames',
  'dependentSchemas',
  'dependentRequired',
  'unevaluatedProperties',
  // Type-agnostic annotations. Allowed for the same reason `x-` extensions are: they say
  // nothing about the type, so a body carrying one alongside `properties` is still an object
  // and must keep the `object` it has always been written out with.
  'description',
  'title',
  '$comment',
  '$id',
  'default',
  'examples',
  'deprecated',
] as const;

/**
 * Keywords that must not sit beside a `$ref` in a node the designer **writes**.
 *
 * `type` is here because `resolveAttributeType` prefers a sibling `type` over following the
 * pointer, so the same attribute would read back differently depending on which route
 * created it; `properties` and `required` because they described the inline object the
 * reference replaces, and `updateAttribute` treats an absent key as "leave it alone", so
 * they have to be cleared explicitly or they stay underneath as orphans.
 *
 * ⚠️ This is a **write** list, not a sanitizer list. `refAttributeUpdates` uses it when a
 * user turns a property into a reference, where clearing stale inline-object state is the
 * whole point. Sanitization runs over every node of every export, including hand-authored
 * ones, where `minProperties`, `maxProperties` and `additionalProperties` beside a `$ref`
 * are the documented draft-2020-12 way to constrain a reference — nothing reads them, they
 * contradict nothing, and deleting them loses authored intent. `REF_INCOMPATIBLE_KEYWORDS`
 * below is what the sanitizer uses.
 */
export const INLINE_OBJECT_KEYWORDS = ['type', 'properties', 'required', 'minProperties', 'maxProperties', 'additionalProperties'] as const;

/**
 * Keywords a sanitizer removes from a node that carries a `$ref`: only the ones that
 * genuinely conflict with delegating the type designation to the referenced entry.
 */
export const REF_INCOMPATIBLE_KEYWORDS = ['type', 'properties', 'required'] as const;

// ============================================================================
// JSON Schema Type Values
// ============================================================================
export const TYPE_OBJECT = 'object';
export const TYPE_ARRAY = 'array';
export const TYPE_STRING = 'string';
export const TYPE_NUMBER = 'number';
export const TYPE_INTEGER = 'integer';
export const TYPE_BOOLEAN = 'boolean';
export const TYPE_NULL = 'null';

// UI-friendly type options for dropdowns
const typeMessages = defineMessages<{
  string: NoMessageValues;
  number: NoMessageValues;
  integer: NoMessageValues;
  boolean: NoMessageValues;
  object: NoMessageValues;
  array: NoMessageValues;
  null: NoMessageValues;
}>({
  string: {
    id: 'schemaConstants.type.string',
    defaultMessage: 'String',
    description:
      'Name of the JSON Schema data type "string", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  number: {
    id: 'schemaConstants.type.number',
    defaultMessage: 'Number',
    description:
      'Name of the JSON Schema data type "number", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  integer: {
    id: 'schemaConstants.type.integer',
    defaultMessage: 'Integer',
    description:
      'Name of the JSON Schema data type "integer", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  boolean: {
    id: 'schemaConstants.type.boolean',
    defaultMessage: 'Boolean',
    description:
      'Name of the JSON Schema data type "boolean", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  object: {
    id: 'schemaConstants.type.object',
    defaultMessage: 'Object',
    description:
      'Name of the JSON Schema data type "object", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  array: {
    id: 'schemaConstants.type.array',
    defaultMessage: 'Array',
    description:
      'Name of the JSON Schema data type "array", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
  null: {
    id: 'schemaConstants.type.null',
    defaultMessage: 'Null',
    description:
      'Name of the JSON Schema data type "null", in the Type drop-down of the schema builder (the attribute inspector and the Add Attribute dialog). The type itself is a JSON Schema keyword; only the name shown is translated.',
  },
});

export const TYPE_OPTIONS = [
  { label: typeMessages.string, value: TYPE_STRING },
  { label: typeMessages.number, value: TYPE_NUMBER },
  { label: typeMessages.integer, value: TYPE_INTEGER },
  { label: typeMessages.boolean, value: TYPE_BOOLEAN },
  { label: typeMessages.object, value: TYPE_OBJECT },
  { label: typeMessages.array, value: TYPE_ARRAY },
  { label: typeMessages.null, value: TYPE_NULL },
];

// Type colors for UI visualization
export const TYPE_COLORS = {
  [TYPE_STRING]: 'blue',
  [TYPE_NUMBER]: 'green',
  [TYPE_INTEGER]: 'green',
  [TYPE_BOOLEAN]: 'grey',
  [TYPE_OBJECT]: 'red',
  [TYPE_ARRAY]: 'purple',
  [TYPE_NULL]: 'grey',
};

// ============================================================================
// AWS IDP Document Type Extensions
// ============================================================================
/** Marks a schema as a document type (top-level class) */
export const X_AWS_IDP_DOCUMENT_TYPE = 'x-aws-idp-document-type';

/** Marks a schema as a policy type (for rule validation) */
export const X_AWS_IDP_POLICY_TYPE = 'x-aws-idp-policy-type';

/**
 * On a policy rule: `{ name, description }`, written by "Mark as reviewed" on the
 * Policy Schema tab. The server's document-specific check
 * (`idp_common.config.rule_specificity`) stops flagging the rule while both still
 * match its current name and description.
 */
export const X_AWS_IDP_SPECIFICITY_REVIEWED = 'x-aws-idp-specificity-reviewed';

/** The Policy Discovery group a policy class accumulates (#608); later uploads naming it find the class by this key */
export const X_AWS_IDP_POLICY_GROUP = 'x-aws-idp-policy-group';

/** The Policy Discovery uploads that built a policy class, oldest first, with the rules each supplied and superseded (#608) */
export const X_AWS_IDP_POLICY_UPLOADS = 'x-aws-idp-policy-uploads';

/** Classification metadata for document type */
export const X_AWS_IDP_CLASSIFICATION = 'x-aws-idp-classification';

/** Regex patterns for classification optimization */
export const X_AWS_IDP_DOCUMENT_NAME_REGEX = 'x-aws-idp-document-name-regex';
export const X_AWS_IDP_PAGE_CONTENT_REGEX = 'x-aws-idp-document-page-content-regex';
/**
 * A misspelling of X_AWS_IDP_PAGE_CONTENT_REGEX that rule validation still reads
 * on a policy class without the current key. The editor loads it under the
 * current key, so a save renames it.
 */
export const LEGACY_X_AWS_IDP_PAGE_CONTENT_REGEX = 'x-aws-idp-page-content-regex';

// Per-class extraction model override (overrides extraction.model)
export const X_AWS_IDP_EXTRACTION_MODEL = 'x-aws-idp-extraction-model';

// Per-class escalation model override. When extraction.agentic.validation
// fail_action is "escalate", failing fields for this class are re-extracted
// with this model (overrides extraction.agentic.validation.escalation_model).
export const X_AWS_IDP_EXTRACTION_ESCALATION_MODEL = 'x-aws-idp-extraction-escalation-model';

/** The empty first option of a model-override drop-down: the class uses the global model. */
export const MODEL_OVERRIDE_DEFAULT_LABEL = defineMessages<{ label: NoMessageValues }>({
  label: {
    id: 'schemaConstants.modelOverride.useGlobalDefault',
    defaultMessage: '(Use global default)',
    description:
      'First option of the extraction and escalation model override drop-downs of a class in the schema builder, and the text shown when no override is set. Choosing it removes the override, so the class uses the global model setting.',
  },
}).label;

/**
 * Bedrock model options for per-class model-override dropdowns in the schema
 * editor (extraction model and escalation model). The leading empty option
 * means "use the global default". Keep in sync with the model enum in
 * patterns/unified/template.yaml.
 */
export const EXTRACTION_MODEL_OVERRIDE_OPTIONS: ReadonlyArray<{ label: string | MessageDescriptor; value: string }> = [
  { label: MODEL_OVERRIDE_DEFAULT_LABEL, value: '' },
  { label: 'us.amazon.nova-lite-v1:0', value: 'us.amazon.nova-lite-v1:0' },
  { label: 'us.amazon.nova-pro-v1:0', value: 'us.amazon.nova-pro-v1:0' },
  { label: 'us.amazon.nova-2-lite-v1:0', value: 'us.amazon.nova-2-lite-v1:0' },
  { label: 'us.anthropic.claude-haiku-4-5-20251001-v1:0', value: 'us.anthropic.claude-haiku-4-5-20251001-v1:0' },
  { label: 'us.anthropic.claude-haiku-5-5', value: 'us.anthropic.claude-haiku-5-5' },
  { label: 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', value: 'us.anthropic.claude-sonnet-4-5-20250929-v1:0' },
  { label: 'us.anthropic.claude-sonnet-4-6', value: 'us.anthropic.claude-sonnet-4-6' },
  { label: 'us.anthropic.claude-sonnet-4-6:1m', value: 'us.anthropic.claude-sonnet-4-6:1m' },
  { label: 'us.anthropic.claude-sonnet-5', value: 'us.anthropic.claude-sonnet-5' },
  { label: 'us.anthropic.claude-sonnet-5:1m', value: 'us.anthropic.claude-sonnet-5:1m' },
  // No ':1m' twin: 1M is Sonnet 5.5's default window and
  // 'us.anthropic.claude-sonnet-5-5:1m' is not an id Bedrock accepts.
  { label: 'us.anthropic.claude-sonnet-5-5', value: 'us.anthropic.claude-sonnet-5-5' },
  // Sonnet 5.6 and Opus 5.6: us. and global. only. Neither has an eu. profile or a
  // ':1m' twin (1M is the default window), so EU deployments use the global. entries.
  { label: 'us.anthropic.claude-sonnet-5-6', value: 'us.anthropic.claude-sonnet-5-6' },
  { label: 'us.anthropic.claude-opus-4-5-20251101-v1:0', value: 'us.anthropic.claude-opus-4-5-20251101-v1:0' },
  { label: 'us.anthropic.claude-opus-4-6-v1', value: 'us.anthropic.claude-opus-4-6-v1' },
  { label: 'us.anthropic.claude-opus-4-6-v1:1m', value: 'us.anthropic.claude-opus-4-6-v1:1m' },
  { label: 'us.anthropic.claude-opus-4-7', value: 'us.anthropic.claude-opus-4-7' },
  { label: 'us.anthropic.claude-opus-4-7:1m', value: 'us.anthropic.claude-opus-4-7:1m' },
  { label: 'us.anthropic.claude-opus-4-8', value: 'us.anthropic.claude-opus-4-8' },
  { label: 'us.anthropic.claude-opus-4-8:1m', value: 'us.anthropic.claude-opus-4-8:1m' },
  { label: 'us.anthropic.claude-opus-5', value: 'us.anthropic.claude-opus-5' },
  { label: 'us.anthropic.claude-opus-5:1m', value: 'us.anthropic.claude-opus-5:1m' },
  { label: 'us.anthropic.claude-opus-5-5', value: 'us.anthropic.claude-opus-5-5' },
  { label: 'us.anthropic.claude-opus-5-5:1m', value: 'us.anthropic.claude-opus-5-5:1m' },
  { label: 'us.anthropic.claude-opus-5-6', value: 'us.anthropic.claude-opus-5-6' },
  // xAI Grok (Converse). Cross-region inference profiles only — there is no
  // in-region or eu. form, so EU deployments use the global. entry below.
  { label: 'us.xai.grok-4.6', value: 'us.xai.grok-4.6' },
  // OpenAI GPT-6 Astra (Converse — NOT the bedrock-mantle path the GPT-5.x
  // entries below use). Cross-region inference profiles only; EU deployments use
  // the global. entry below.
  { label: 'us.openai.gpt-6-astra', value: 'us.openai.gpt-6-astra' },
  // OpenAI GPT-5.x (bedrock-mantle Responses API) - US regions only
  { label: 'openai.gpt-5.4', value: 'openai.gpt-5.4' },
  { label: 'openai.gpt-5.5', value: 'openai.gpt-5.5' },
  { label: 'openai.gpt-5.6-sol', value: 'openai.gpt-5.6-sol' },
  { label: 'openai.gpt-5.6-terra', value: 'openai.gpt-5.6-terra' },
  { label: 'openai.gpt-5.6-luna', value: 'openai.gpt-5.6-luna' },
  { label: 'eu.amazon.nova-lite-v1:0', value: 'eu.amazon.nova-lite-v1:0' },
  { label: 'eu.amazon.nova-pro-v1:0', value: 'eu.amazon.nova-pro-v1:0' },
  { label: 'eu.amazon.nova-2-lite-v1:0', value: 'eu.amazon.nova-2-lite-v1:0' },
  { label: 'eu.anthropic.claude-haiku-4-5-20251001-v1:0', value: 'eu.anthropic.claude-haiku-4-5-20251001-v1:0' },
  { label: 'eu.anthropic.claude-haiku-5-5', value: 'eu.anthropic.claude-haiku-5-5' },
  { label: 'eu.anthropic.claude-sonnet-4-5-20250929-v1:0', value: 'eu.anthropic.claude-sonnet-4-5-20250929-v1:0' },
  { label: 'eu.anthropic.claude-sonnet-4-6', value: 'eu.anthropic.claude-sonnet-4-6' },
  { label: 'eu.anthropic.claude-sonnet-4-6:1m', value: 'eu.anthropic.claude-sonnet-4-6:1m' },
  { label: 'eu.anthropic.claude-sonnet-5', value: 'eu.anthropic.claude-sonnet-5' },
  { label: 'eu.anthropic.claude-sonnet-5:1m', value: 'eu.anthropic.claude-sonnet-5:1m' },
  { label: 'eu.anthropic.claude-sonnet-5-5', value: 'eu.anthropic.claude-sonnet-5-5' },
  { label: 'eu.anthropic.claude-opus-4-5-20251101-v1:0', value: 'eu.anthropic.claude-opus-4-5-20251101-v1:0' },
  { label: 'eu.anthropic.claude-opus-4-6-v1', value: 'eu.anthropic.claude-opus-4-6-v1' },
  { label: 'eu.anthropic.claude-opus-4-6-v1:1m', value: 'eu.anthropic.claude-opus-4-6-v1:1m' },
  { label: 'eu.anthropic.claude-opus-4-7', value: 'eu.anthropic.claude-opus-4-7' },
  { label: 'eu.anthropic.claude-opus-4-7:1m', value: 'eu.anthropic.claude-opus-4-7:1m' },
  { label: 'eu.anthropic.claude-opus-4-8', value: 'eu.anthropic.claude-opus-4-8' },
  { label: 'eu.anthropic.claude-opus-4-8:1m', value: 'eu.anthropic.claude-opus-4-8:1m' },
  { label: 'eu.anthropic.claude-opus-5', value: 'eu.anthropic.claude-opus-5' },
  { label: 'eu.anthropic.claude-opus-5:1m', value: 'eu.anthropic.claude-opus-5:1m' },
  { label: 'eu.anthropic.claude-opus-5-5', value: 'eu.anthropic.claude-opus-5-5' },
  { label: 'eu.anthropic.claude-opus-5-5:1m', value: 'eu.anthropic.claude-opus-5-5:1m' },
  // Canada (Central) - the only ca. profile AWS offers
  { label: 'ca.amazon.nova-lite-v1:0', value: 'ca.amazon.nova-lite-v1:0' },
  { label: 'global.amazon.nova-2-lite-v1:0', value: 'global.amazon.nova-2-lite-v1:0' },
  {
    label: 'global.anthropic.claude-haiku-4-5-20251001-v1:0',
    value: 'global.anthropic.claude-haiku-4-5-20251001-v1:0',
  },
  { label: 'global.anthropic.claude-haiku-5-5', value: 'global.anthropic.claude-haiku-5-5' },
  {
    label: 'global.anthropic.claude-sonnet-4-5-20250929-v1:0',
    value: 'global.anthropic.claude-sonnet-4-5-20250929-v1:0',
  },
  { label: 'global.anthropic.claude-sonnet-4-6', value: 'global.anthropic.claude-sonnet-4-6' },
  { label: 'global.anthropic.claude-sonnet-4-6:1m', value: 'global.anthropic.claude-sonnet-4-6:1m' },
  { label: 'global.anthropic.claude-sonnet-5', value: 'global.anthropic.claude-sonnet-5' },
  { label: 'global.anthropic.claude-sonnet-5:1m', value: 'global.anthropic.claude-sonnet-5:1m' },
  { label: 'global.anthropic.claude-sonnet-5-5', value: 'global.anthropic.claude-sonnet-5-5' },
  { label: 'global.anthropic.claude-sonnet-5-6', value: 'global.anthropic.claude-sonnet-5-6' },
  {
    label: 'global.anthropic.claude-opus-4-5-20251101-v1:0',
    value: 'global.anthropic.claude-opus-4-5-20251101-v1:0',
  },
  { label: 'global.anthropic.claude-opus-4-6-v1', value: 'global.anthropic.claude-opus-4-6-v1' },
  { label: 'global.anthropic.claude-opus-4-6-v1:1m', value: 'global.anthropic.claude-opus-4-6-v1:1m' },
  { label: 'global.anthropic.claude-opus-4-7', value: 'global.anthropic.claude-opus-4-7' },
  { label: 'global.anthropic.claude-opus-4-7:1m', value: 'global.anthropic.claude-opus-4-7:1m' },
  { label: 'global.anthropic.claude-opus-4-8', value: 'global.anthropic.claude-opus-4-8' },
  { label: 'global.anthropic.claude-opus-4-8:1m', value: 'global.anthropic.claude-opus-4-8:1m' },
  { label: 'global.anthropic.claude-opus-5', value: 'global.anthropic.claude-opus-5' },
  { label: 'global.anthropic.claude-opus-5:1m', value: 'global.anthropic.claude-opus-5:1m' },
  { label: 'global.anthropic.claude-opus-5-5', value: 'global.anthropic.claude-opus-5-5' },
  { label: 'global.anthropic.claude-opus-5-5:1m', value: 'global.anthropic.claude-opus-5-5:1m' },
  { label: 'global.anthropic.claude-opus-5-6', value: 'global.anthropic.claude-opus-5-6' },
  { label: 'global.xai.grok-4.6', value: 'global.xai.grok-4.6' },
  { label: 'global.openai.gpt-6-astra', value: 'global.openai.gpt-6-astra' },
];

// Per-class extraction prompt overrides (override extraction.system_prompt /
// extraction.task_prompt for this class). Absent => use the global prompts.
export const X_AWS_IDP_EXTRACTION_SYSTEM_PROMPT = 'x-aws-idp-extraction-system-prompt';
export const X_AWS_IDP_EXTRACTION_TASK_PROMPT = 'x-aws-idp-extraction-task-prompt';

/**
 * Mark a class as excluded from downstream processing. When true, sections
 * classified as this class are skipped by extraction, assessment,
 * summarization, rule validation, and evaluation. Useful for static
 * boilerplate (instructions, legal warnings, cover pages, etc.).
 */
export const X_AWS_IDP_EXCLUDE_FROM_PROCESSING = 'x-aws-idp-exclude-from-processing';

/**
 * Optional short category for why a class is excluded
 * (e.g. "instructions", "legal", "cover-page"). Shown in UI section badges
 * and in evaluation report annotations.
 */
export const X_AWS_IDP_EXCLUSION_REASON = 'x-aws-idp-exclusion-reason';

/**
 * Optional class description for the decision-model section labeler
 * (`section_classification.method: decision_model`), used in place of the class
 * description when set. Mirrors `X_AWS_IDP_DECISION_MODEL_DESCRIPTION` in
 * `idp_common/config/schema_constants.py`.
 */
export const X_AWS_IDP_DECISION_MODEL_DESCRIPTION = 'x-aws-idp-decision-model-description';

/**
 * Class-level: names the top-level array property whose length is the
 * section's instance count, for a class already modelled as a packet of
 * records (one element per document). Purely a signal - it does not change
 * the extraction shape. Must stay in sync with schema_constants.py.
 */
export const X_AWS_IDP_INSTANCE_ARRAY = 'x-aws-idp-instance-array';

/**
 * On a top-level array property: the item field (or list of item fields) that
 * identifies one row. When Advanced extraction shards a section, rows several
 * shards each extracted for the same record are merged into one. Must stay in
 * sync with schema_constants.py.
 */
export const X_AWS_IDP_ROW_KEY = 'x-aws-idp-row-key';

/**
 * Class-level: replace the class's EFFECTIVE schema with a List-of-Class
 * wrapper, `{instances: {type: array, items: <the original class schema>}}`, so
 * a section holding several records of this class extracts every one of them
 * instead of silently returning only the first.
 *
 * The counterpart to X_AWS_IDP_INSTANCE_ARRAY above and mutually exclusive with
 * it: that key NAMES an array the class already has, this one CREATES one.
 * Changes the shape of inference_result, so evaluation baselines for the class
 * must be migrated. Must stay in sync with schema_constants.py.
 */
export const X_AWS_IDP_MULTI_INSTANCE = 'x-aws-idp-multi-instance';

/**
 * Class-level opt-IN that keeps Simple + integrated (1S-TopK) confidence on a
 * class that declares list fields. Without it such a class is scored in a
 * separate pass, because Simple + integrated silently drops list rows (measured
 * at 100+ rows on the shipped default model). Must stay in sync with
 * schema_constants.py.
 */
export const X_AWS_IDP_ALLOW_INTEGRATED_LISTS = 'x-aws-idp-allow-integrated-lists';

/**
 * Declares the named page sub-types a class can include. Each entry has a
 * `name`, optional `description`, and `x-aws-idp-document-page-content-regex`
 * used to detect the page type from per-page OCR text.
 */
export const X_AWS_IDP_PAGE_TYPES = 'x-aws-idp-page-types';

/**
 * On a property: declares which page sub-types contain the property's
 * source data. If none of the listed page types are present in the section,
 * the property is treated as MISSING (vs BLANK when the page is present
 * but the field is empty).
 */
export const X_AWS_IDP_SOURCE_PAGE_TYPES = 'x-aws-idp-source-page-types';

// ============================================================================
// AWS IDP Validation Engine Extensions (Per-Rule Engine Selection)
// ============================================================================
/** Per-rule validation engine selector (values: "llm" or "z3") */
export const X_AWS_IDP_VALIDATION_ENGINE = 'x-aws-idp-validation-engine';

/** Per-rule unique identifier for Z3 rules (maps to RuleJSON file on S3) */
export const X_AWS_IDP_RULE_ID = 'x-aws-idp-rule-id';

/** Per-rule inline RuleJSON object for Z3 validation (embedded in config) */
export const X_AWS_IDP_RULE_JSON = 'x-aws-idp-rule-json';

// UI-friendly validation engine options for dropdowns
const validationEngineMessages = defineMessages<{ llm: NoMessageValues; z3: NoMessageValues }>({
  llm: {
    id: 'schemaConstants.validationEngine.llm',
    defaultMessage: 'Semantic (LLM)',
    description:
      'Name of the validation engine that checks a policy rule with a language model, in the Validation Engine drop-down of a policy rule in the schema builder. LLM is an acronym for large language model.',
  },
  z3: {
    id: 'schemaConstants.validationEngine.z3',
    defaultMessage: 'Symbolic (Z3)',
    description:
      'Name of the validation engine that checks a policy rule with the Z3 symbolic solver, in the Validation Engine drop-down of a policy rule in the schema builder. Z3 is the name of the solver and stays as it is.',
  },
});

export const VALIDATION_ENGINE_OPTIONS = [
  { label: validationEngineMessages.llm, value: 'llm' },
  { label: validationEngineMessages.z3, value: 'z3' },
];

// ============================================================================
// AWS IDP List-Specific Extensions
// ============================================================================
/** Description for list items */
export const X_AWS_IDP_LIST_ITEM_DESCRIPTION = 'x-aws-idp-list-item-description';

/** Original attribute name (preserved from legacy format) */
export const X_AWS_IDP_ORIGINAL_NAME = 'x-aws-idp-original-name';

// ============================================================================
// AWS IDP Evaluation Extensions (Stickler-based Baseline Accuracy)
// ============================================================================
/** Evaluation method for baseline comparison */
export const X_AWS_IDP_EVALUATION_METHOD = 'x-aws-idp-evaluation-method';

/** Evaluation threshold for baseline match (0.0 to 1.0) */
export const X_AWS_IDP_EVALUATION_THRESHOLD = 'x-aws-idp-evaluation-threshold';

/** Evaluation weight for field importance (business criticality) */
export const X_AWS_IDP_EVALUATION_WEIGHT = 'x-aws-idp-evaluation-weight';

/** Overall match threshold for document-level evaluation (0.0 to 1.0) */
export const X_AWS_IDP_EVALUATION_MATCH_THRESHOLD = 'x-aws-idp-evaluation-match-threshold';

/** Evaluation model name (optional, defaults to document type name) */
export const X_AWS_IDP_EVALUATION_MODEL_NAME = 'x-aws-idp-evaluation-model-name';

// Valid evaluation methods
export const EVALUATION_METHOD_EXACT = 'EXACT';
export const EVALUATION_METHOD_NUMERIC_EXACT = 'NUMERIC_EXACT';
export const EVALUATION_METHOD_FUZZY = 'FUZZY';
export const EVALUATION_METHOD_LEVENSHTEIN = 'LEVENSHTEIN';
export const EVALUATION_METHOD_SEMANTIC = 'SEMANTIC';
export const EVALUATION_METHOD_DATE = 'DATE';
export const EVALUATION_METHOD_LLM = 'LLM';
export const EVALUATION_METHOD_HUNGARIAN = 'HUNGARIAN';

export const VALID_EVALUATION_METHODS = [
  EVALUATION_METHOD_EXACT,
  EVALUATION_METHOD_NUMERIC_EXACT,
  EVALUATION_METHOD_FUZZY,
  EVALUATION_METHOD_LEVENSHTEIN,
  EVALUATION_METHOD_SEMANTIC,
  EVALUATION_METHOD_DATE,
  EVALUATION_METHOD_LLM,
  EVALUATION_METHOD_HUNGARIAN,
];

// UI-friendly evaluation method options with descriptions and validation metadata
const evaluationMethodMessages = defineMessages<{
  exact: NoMessageValues;
  numericExact: NoMessageValues;
  fuzzy: NoMessageValues;
  levenshtein: NoMessageValues;
  semantic: NoMessageValues;
  date: NoMessageValues;
  llm: NoMessageValues;
  hungarian: NoMessageValues;
}>({
  exact: {
    id: 'schemaConstants.evaluationMethod.exact',
    defaultMessage: 'Exact',
    description: 'Name of the Exact evaluation method, which compares a field with its baseline value character by character.',
  },
  numericExact: {
    id: 'schemaConstants.evaluationMethod.numericExact',
    defaultMessage: 'Numeric Exact',
    description: 'Name of the Numeric Exact evaluation method, which compares a field with its baseline value as numbers.',
  },
  fuzzy: {
    id: 'schemaConstants.evaluationMethod.fuzzy',
    defaultMessage: 'Fuzzy',
    description:
      'Name of the Fuzzy evaluation method, which accepts small differences in formatting between a field and its baseline value.',
  },
  levenshtein: {
    id: 'schemaConstants.evaluationMethod.levenshtein',
    defaultMessage: 'Levenshtein',
    description:
      'Name of the Levenshtein evaluation method, which scores how many edits separate a field from its baseline value. Levenshtein is a surname (the edit distance).',
  },
  semantic: {
    id: 'schemaConstants.evaluationMethod.semantic',
    defaultMessage: 'Semantic',
    description: 'Name of the Semantic evaluation method, which compares the meaning of a field and its baseline value.',
  },
  date: {
    id: 'schemaConstants.evaluationMethod.date',
    defaultMessage: 'Date',
    description: 'Name of the Date evaluation method, which compares a field with its baseline value as dates.',
  },
  llm: {
    id: 'schemaConstants.evaluationMethod.llm',
    defaultMessage: 'LLM',
    description:
      'Name of the LLM evaluation method, which has a language model judge whether a field and its baseline value are equivalent. LLM is an acronym for large language model.',
  },
  hungarian: {
    id: 'schemaConstants.evaluationMethod.hungarian',
    defaultMessage: 'Hungarian',
    description:
      'Name of the Hungarian evaluation method, which pairs the items of two lists of objects optimally (the Hungarian algorithm). Only offered for lists of objects.',
  },
});

const evaluationMethodDescriptionMessages = defineMessages<{
  exact: NoMessageValues;
  numericExact: NoMessageValues;
  fuzzy: NoMessageValues;
  levenshtein: NoMessageValues;
  semantic: NoMessageValues;
  date: NoMessageValues;
  llm: NoMessageValues;
  hungarian: NoMessageValues;
}>({
  exact: {
    id: 'schemaConstants.evaluationMethodDescription.exact',
    defaultMessage: 'Character-by-character match after normalization',
    description: 'Explanation under the Exact option of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  numericExact: {
    id: 'schemaConstants.evaluationMethodDescription.numericExact',
    defaultMessage: 'Numeric comparison (currency/format normalized)',
    description: 'Explanation under the Numeric Exact option of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  fuzzy: {
    id: 'schemaConstants.evaluationMethodDescription.fuzzy',
    defaultMessage: 'Allows minor formatting variations',
    description: 'Explanation under the Fuzzy option of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  levenshtein: {
    id: 'schemaConstants.evaluationMethodDescription.levenshtein',
    defaultMessage: 'String distance-based matching',
    description: 'Explanation under the Levenshtein option of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  semantic: {
    id: 'schemaConstants.evaluationMethodDescription.semantic',
    defaultMessage: 'Embedding-based meaning comparison',
    description: 'Explanation under the Semantic option of the Evaluation Method drop-down of an attribute in the schema builder.',
  },
  date: {
    id: 'schemaConstants.evaluationMethodDescription.date',
    defaultMessage: 'Format-insensitive date matching (e.g. 01/05/2024 = 2024-01-05)',
    description:
      'Explanation under the Date option of the Evaluation Method drop-down of an attribute in the schema builder. The two dates after "e.g." are examples of two spellings of one date; keep them as they are.',
  },
  llm: {
    id: 'schemaConstants.evaluationMethodDescription.llm',
    defaultMessage: 'AI-powered functional equivalence',
    description:
      'Explanation under the LLM option of the Evaluation Method drop-down of an attribute in the schema builder. AI means artificial intelligence.',
  },
  hungarian: {
    id: 'schemaConstants.evaluationMethodDescription.hungarian',
    defaultMessage: 'Optimal matching for arrays of objects (List[Object] only)',
    description:
      "Explanation under the Hungarian option of the Evaluation Method drop-down of an attribute in the schema builder. List[Object] is the schema builder's name for a list of objects; keep it as it is.",
  },
});

export const EVALUATION_METHOD_OPTIONS = [
  {
    label: evaluationMethodMessages.exact,
    value: EVALUATION_METHOD_EXACT,
    description: evaluationMethodDescriptionMessages.exact,
    validFor: [TYPE_STRING, TYPE_NUMBER, TYPE_INTEGER, TYPE_BOOLEAN],
  },
  {
    label: evaluationMethodMessages.numericExact,
    value: EVALUATION_METHOD_NUMERIC_EXACT,
    description: evaluationMethodDescriptionMessages.numericExact,
    validFor: [TYPE_NUMBER, TYPE_INTEGER, TYPE_STRING],
  },
  {
    label: evaluationMethodMessages.fuzzy,
    value: EVALUATION_METHOD_FUZZY,
    description: evaluationMethodDescriptionMessages.fuzzy,
    validFor: [TYPE_STRING],
  },
  {
    label: evaluationMethodMessages.levenshtein,
    value: EVALUATION_METHOD_LEVENSHTEIN,
    description: evaluationMethodDescriptionMessages.levenshtein,
    validFor: [TYPE_STRING],
  },
  {
    label: evaluationMethodMessages.semantic,
    value: EVALUATION_METHOD_SEMANTIC,
    description: evaluationMethodDescriptionMessages.semantic,
    validFor: [TYPE_STRING, TYPE_OBJECT],
  },
  {
    label: evaluationMethodMessages.date,
    value: EVALUATION_METHOD_DATE,
    description: evaluationMethodDescriptionMessages.date,
    validFor: [TYPE_STRING],
  },
  {
    label: evaluationMethodMessages.llm,
    value: EVALUATION_METHOD_LLM,
    description: evaluationMethodDescriptionMessages.llm,
    validFor: [TYPE_STRING, TYPE_OBJECT],
  },
  {
    label: evaluationMethodMessages.hungarian,
    value: EVALUATION_METHOD_HUNGARIAN,
    description: evaluationMethodDescriptionMessages.hungarian,
    validFor: [TYPE_ARRAY],
    requiresStructuredItems: true, // Only for arrays with object items
  },
];

// Default threshold values per evaluation method (for regular fields)
// Only methods that use similarity thresholds have defaults here
export const EVALUATION_THRESHOLD_DEFAULTS = {
  [EVALUATION_METHOD_FUZZY]: 0.85,
  [EVALUATION_METHOD_LEVENSHTEIN]: 0.8,
  [EVALUATION_METHOD_SEMANTIC]: 0.7,
  // No defaults for EXACT (binary), NUMERIC_EXACT (uses tolerance), LLM (binary)
};

// Default match_threshold values per evaluation method (for structured arrays)
// Note: Only HUNGARIAN uses match_threshold. LLM evaluates arrays semantically without match_threshold.
export const EVALUATION_MATCH_THRESHOLD_DEFAULTS = {
  [EVALUATION_METHOD_HUNGARIAN]: 0.8,
};

// Methods that require threshold configuration (for non-array fields)
// Only methods that use similarity-based scoring require thresholds
export const METHODS_REQUIRING_THRESHOLD = [
  EVALUATION_METHOD_FUZZY,
  EVALUATION_METHOD_LEVENSHTEIN,
  EVALUATION_METHOD_SEMANTIC,
  // EXACT, NUMERIC_EXACT, and LLM do not use thresholds
];

// Methods that require match_threshold configuration (for structured arrays)
// Note: Only HUNGARIAN uses match_threshold for item-by-item optimal matching.
// LLM evaluates arrays semantically as a whole and does not use match_threshold.
export const METHODS_REQUIRING_MATCH_THRESHOLD = [EVALUATION_METHOD_HUNGARIAN];

// ============================================================================
// AWS IDP Assessment Extensions (Extraction Confidence Alerts)
// ============================================================================
/** Confidence threshold for extraction quality alerts (0.0 to 1.0) */
export const X_AWS_IDP_CONFIDENCE_THRESHOLD = 'x-aws-idp-confidence-threshold';

// ============================================================================
// AWS IDP Prompt Extensions
// ============================================================================
/** Custom prompt override for attribute extraction */
export const X_AWS_IDP_PROMPT_OVERRIDE = 'x-aws-idp-prompt-override';

/** Maximum length for prompt overrides */
export const MAX_PROMPT_OVERRIDE_LENGTH = 10000;

// ============================================================================
// AWS IDP Example Extensions
// ============================================================================
/** Extensions for few-shot example support */
export const X_AWS_IDP_EXAMPLES = 'x-aws-idp-examples';
export const X_AWS_IDP_CLASS_PROMPT = 'x-aws-idp-class-prompt';
export const X_AWS_IDP_ATTRIBUTES_PROMPT = 'x-aws-idp-attributes-prompt';
export const X_AWS_IDP_IMAGE_PATH = 'x-aws-idp-image-path';

// ============================================================================
// Legacy Format Field Names (for migration reference)
// ============================================================================
export const LEGACY_ATTRIBUTES = 'attributes';
export const LEGACY_NAME = 'name';
export const LEGACY_DESCRIPTION = 'description';
export const LEGACY_ATTRIBUTE_TYPE = 'attributeType';
export const LEGACY_GROUP_ATTRIBUTES = 'groupAttributes';
export const LEGACY_LIST_ITEM_TEMPLATE = 'listItemTemplate';
export const LEGACY_ITEM_ATTRIBUTES = 'itemAttributes';
export const LEGACY_ITEM_DESCRIPTION = 'itemDescription';

// Legacy attribute type values (deprecated - use JSON Schema types instead)
export const ATTRIBUTE_TYPE_SIMPLE = 'simple';
export const ATTRIBUTE_TYPE_GROUP = 'group';
export const ATTRIBUTE_TYPE_LIST = 'list';

// ============================================================================
// JSON Schema Format Options (with examples for UI display)
// See: https://json-schema.org/understanding-json-schema/reference/string#built-in-formats
// ============================================================================
const formatMessages = defineMessages<{
  none: NoMessageValues;
  date: NoMessageValues;
  time: NoMessageValues;
  dateTime: NoMessageValues;
  duration: NoMessageValues;
  email: NoMessageValues;
  idnEmail: NoMessageValues;
  hostname: NoMessageValues;
  idnHostname: NoMessageValues;
  ipv4: NoMessageValues;
  ipv6: NoMessageValues;
  uri: NoMessageValues;
  uriReference: NoMessageValues;
  iri: NoMessageValues;
  iriReference: NoMessageValues;
  uriTemplate: NoMessageValues;
  jsonPointer: NoMessageValues;
  relativeJsonPointer: NoMessageValues;
  regex: NoMessageValues;
  uuid: NoMessageValues;
}>({
  none: {
    id: 'schemaConstants.format.none',
    defaultMessage: 'None',
    description:
      'Name of the "no format" choice of the Format drop-down of a string attribute in the schema builder. Choosing it applies no JSON Schema format check.',
  },
  date: {
    id: 'schemaConstants.format.date',
    defaultMessage: 'Date (e.g., 2024-12-25)',
    description:
      'Name of the JSON Schema string format "Date", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  time: {
    id: 'schemaConstants.format.time',
    defaultMessage: 'Time (e.g., 14:30:00)',
    description:
      'Name of the JSON Schema string format "Time", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  dateTime: {
    id: 'schemaConstants.format.dateTime',
    defaultMessage: 'Date-Time (e.g., 2024-12-25T14:30:00Z)',
    description:
      'Name of the JSON Schema string format "Date-Time", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  duration: {
    id: 'schemaConstants.format.duration',
    defaultMessage: 'Duration (e.g., P3Y6M4D)',
    description:
      'Name of the JSON Schema string format "Duration", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  email: {
    id: 'schemaConstants.format.email',
    defaultMessage: 'Email (e.g., user@example.com)',
    description:
      'Name of the JSON Schema string format "Email", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  idnEmail: {
    id: 'schemaConstants.format.idnEmail',
    defaultMessage: 'IDN Email (e.g., user@example.com)',
    description:
      'Name of the JSON Schema string format "IDN Email", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  hostname: {
    id: 'schemaConstants.format.hostname',
    defaultMessage: 'Hostname (e.g., example.com)',
    description:
      'Name of the JSON Schema string format "Hostname", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  idnHostname: {
    id: 'schemaConstants.format.idnHostname',
    defaultMessage: 'IDN Hostname (e.g., example.com)',
    description:
      'Name of the JSON Schema string format "IDN Hostname", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  ipv4: {
    id: 'schemaConstants.format.ipv4',
    defaultMessage: 'IPv4 (e.g., 192.168.1.1)',
    description:
      'Name of the JSON Schema string format "IPv4", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  ipv6: {
    id: 'schemaConstants.format.ipv6',
    defaultMessage: 'IPv6 (e.g., 2001:db8::1)',
    description:
      'Name of the JSON Schema string format "IPv6", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  uri: {
    id: 'schemaConstants.format.uri',
    defaultMessage: 'URI (e.g., https://example.com/path)',
    description:
      'Name of the JSON Schema string format "URI", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  uriReference: {
    id: 'schemaConstants.format.uriReference',
    defaultMessage: 'URI Reference (e.g., /path/to/resource)',
    description:
      'Name of the JSON Schema string format "URI Reference", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  iri: {
    id: 'schemaConstants.format.iri',
    defaultMessage: 'IRI (e.g., https://example.com/path)',
    description:
      'Name of the JSON Schema string format "IRI", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  iriReference: {
    id: 'schemaConstants.format.iriReference',
    defaultMessage: 'IRI Reference',
    description:
      'Name of the JSON Schema string format "IRI Reference", in the Format drop-down of a string attribute in the schema builder.',
  },
  uriTemplate: {
    id: 'schemaConstants.format.uriTemplate',
    defaultMessage: "URI Template (e.g., /users/'{'id'}')",
    description:
      'Name of the JSON Schema string format "URI Template", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  jsonPointer: {
    id: 'schemaConstants.format.jsonPointer',
    defaultMessage: 'JSON Pointer (e.g., /foo/bar)',
    description:
      'Name of the JSON Schema string format "JSON Pointer", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  relativeJsonPointer: {
    id: 'schemaConstants.format.relativeJsonPointer',
    defaultMessage: 'Relative JSON Pointer (e.g., 1/foo)',
    description:
      'Name of the JSON Schema string format "Relative JSON Pointer", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  regex: {
    id: 'schemaConstants.format.regex',
    defaultMessage: 'Regex (e.g., ^[a-z]+$)',
    description:
      'Name of the JSON Schema string format "Regex", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
  uuid: {
    id: 'schemaConstants.format.uuid',
    defaultMessage: 'UUID (e.g., 550e8400-e29b-41d4-a716-446655440000)',
    description:
      'Name of the JSON Schema string format "UUID", in the Format drop-down of a string attribute in the schema builder. The text after "e.g." is a literal example value of that format: keep the example exactly as written and translate only "e.g." and the name.',
  },
});

const formatDescriptionMessages = defineMessages<{
  none: NoMessageValues;
  date: NoMessageValues;
  time: NoMessageValues;
  dateTime: NoMessageValues;
  duration: NoMessageValues;
  email: NoMessageValues;
  idnEmail: NoMessageValues;
  hostname: NoMessageValues;
  idnHostname: NoMessageValues;
  ipv4: NoMessageValues;
  ipv6: NoMessageValues;
  uri: NoMessageValues;
  uriReference: NoMessageValues;
  iri: NoMessageValues;
  iriReference: NoMessageValues;
  uriTemplate: NoMessageValues;
  jsonPointer: NoMessageValues;
  relativeJsonPointer: NoMessageValues;
  regex: NoMessageValues;
  uuid: NoMessageValues;
}>({
  none: {
    id: 'schemaConstants.formatDescription.none',
    defaultMessage: 'No format validation',
    description: 'Explanation under the None option of the Format drop-down of a string attribute in the schema builder.',
  },
  date: {
    id: 'schemaConstants.formatDescription.date',
    defaultMessage: 'ISO 8601 date: YYYY-MM-DD',
    description:
      'Explanation under the "Date" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  time: {
    id: 'schemaConstants.formatDescription.time',
    defaultMessage: 'ISO 8601 time: HH:MM:SS',
    description:
      'Explanation under the "Time" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  dateTime: {
    id: 'schemaConstants.formatDescription.dateTime',
    defaultMessage: 'ISO 8601 date-time',
    description:
      'Explanation under the "Date-Time" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  duration: {
    id: 'schemaConstants.formatDescription.duration',
    defaultMessage: 'ISO 8601 duration',
    description:
      'Explanation under the "Duration" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  email: {
    id: 'schemaConstants.formatDescription.email',
    defaultMessage: 'RFC 5321 email address',
    description:
      'Explanation under the "Email" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  idnEmail: {
    id: 'schemaConstants.formatDescription.idnEmail',
    defaultMessage: 'Internationalized email',
    description:
      'Explanation under the "IDN Email" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  hostname: {
    id: 'schemaConstants.formatDescription.hostname',
    defaultMessage: 'RFC 1123 hostname',
    description:
      'Explanation under the "Hostname" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  idnHostname: {
    id: 'schemaConstants.formatDescription.idnHostname',
    defaultMessage: 'Internationalized hostname',
    description:
      'Explanation under the "IDN Hostname" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  ipv4: {
    id: 'schemaConstants.formatDescription.ipv4',
    defaultMessage: 'IPv4 address',
    description:
      'Explanation under the "IPv4" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  ipv6: {
    id: 'schemaConstants.formatDescription.ipv6',
    defaultMessage: 'IPv6 address',
    description:
      'Explanation under the "IPv6" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  uri: {
    id: 'schemaConstants.formatDescription.uri',
    defaultMessage: 'RFC 3986 URI',
    description:
      'Explanation under the "URI" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  uriReference: {
    id: 'schemaConstants.formatDescription.uriReference',
    defaultMessage: 'URI or relative reference',
    description:
      'Explanation under the "URI Reference" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  iri: {
    id: 'schemaConstants.formatDescription.iri',
    defaultMessage: 'Internationalized URI',
    description:
      'Explanation under the "IRI" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  iriReference: {
    id: 'schemaConstants.formatDescription.iriReference',
    defaultMessage: 'IRI or relative reference',
    description:
      'Explanation under the "IRI Reference" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  uriTemplate: {
    id: 'schemaConstants.formatDescription.uriTemplate',
    defaultMessage: 'RFC 6570 URI template',
    description:
      'Explanation under the "URI Template" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  jsonPointer: {
    id: 'schemaConstants.formatDescription.jsonPointer',
    defaultMessage: 'RFC 6901 JSON pointer',
    description:
      'Explanation under the "JSON Pointer" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  relativeJsonPointer: {
    id: 'schemaConstants.formatDescription.relativeJsonPointer',
    defaultMessage: 'Relative JSON pointer',
    description:
      'Explanation under the "Relative JSON Pointer" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  regex: {
    id: 'schemaConstants.formatDescription.regex',
    defaultMessage: 'ECMA-262 regular expression',
    description:
      'Explanation under the "Regex" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
  uuid: {
    id: 'schemaConstants.formatDescription.uuid',
    defaultMessage: 'RFC 4122 UUID',
    description:
      'Explanation under the "UUID" option of the Format drop-down of a string attribute in the schema builder. Standard names and numbers (ISO 8601, RFC) stay as they are.',
  },
});

export const FORMAT_OPTIONS = [
  { label: formatMessages.none, value: '', description: formatDescriptionMessages.none },
  { label: formatMessages.date, value: 'date', description: formatDescriptionMessages.date },
  { label: formatMessages.time, value: 'time', description: formatDescriptionMessages.time },
  { label: formatMessages.dateTime, value: 'date-time', description: formatDescriptionMessages.dateTime },
  { label: formatMessages.duration, value: 'duration', description: formatDescriptionMessages.duration },
  { label: formatMessages.email, value: 'email', description: formatDescriptionMessages.email },
  { label: formatMessages.idnEmail, value: 'idn-email', description: formatDescriptionMessages.idnEmail },
  { label: formatMessages.hostname, value: 'hostname', description: formatDescriptionMessages.hostname },
  { label: formatMessages.idnHostname, value: 'idn-hostname', description: formatDescriptionMessages.idnHostname },
  { label: formatMessages.ipv4, value: 'ipv4', description: formatDescriptionMessages.ipv4 },
  { label: formatMessages.ipv6, value: 'ipv6', description: formatDescriptionMessages.ipv6 },
  { label: formatMessages.uri, value: 'uri', description: formatDescriptionMessages.uri },
  { label: formatMessages.uriReference, value: 'uri-reference', description: formatDescriptionMessages.uriReference },
  { label: formatMessages.iri, value: 'iri', description: formatDescriptionMessages.iri },
  { label: formatMessages.iriReference, value: 'iri-reference', description: formatDescriptionMessages.iriReference },
  { label: formatMessages.uriTemplate, value: 'uri-template', description: formatDescriptionMessages.uriTemplate },
  { label: formatMessages.jsonPointer, value: 'json-pointer', description: formatDescriptionMessages.jsonPointer },
  { label: formatMessages.relativeJsonPointer, value: 'relative-json-pointer', description: formatDescriptionMessages.relativeJsonPointer },
  { label: formatMessages.regex, value: 'regex', description: formatDescriptionMessages.regex },
  { label: formatMessages.uuid, value: 'uuid', description: formatDescriptionMessages.uuid },
];

// ============================================================================
// Default Values
// ============================================================================
/** Default JSON Schema version */
export const DEFAULT_SCHEMA_VERSION = 'https://json-schema.org/draft/2020-12/schema';

/** Default confidence threshold */
export const DEFAULT_CONFIDENCE_THRESHOLD = 0.9;

// ============================================================================
// Decision models (System One API)
// ============================================================================
/**
 * The decision-model question types, in the order the UI offers them. Mirrors
 * QUESTION_TYPES in lib/idp_common_pkg/idp_common/decision_model/wire.py; kept in
 * step by scripts/tests/test_decision_question_types_parity.py.
 */
export const DECISION_QUESTION_TYPES = ['noul', 'choice', 'score'] as const;
export type DecisionQuestionType = (typeof DECISION_QUESTION_TYPES)[number];

const decisionQuestionTypeMessages = defineMessages<{ noul: NoMessageValues; choice: NoMessageValues; score: NoMessageValues }>({
  noul: {
    id: 'schemaConstants.decisionQuestionType.noul',
    defaultMessage: 'Yes / no',
    description: 'Name of the "noul" question type of a decision model, in the question type choice of the decision model editor.',
  },
  choice: {
    id: 'schemaConstants.decisionQuestionType.choice',
    defaultMessage: 'Choice',
    description: 'Name of the "choice" question type of a decision model, in the question type choice of the decision model editor.',
  },
  score: {
    id: 'schemaConstants.decisionQuestionType.score',
    defaultMessage: 'Score',
    description: 'Name of the "score" question type of a decision model, in the question type choice of the decision model editor.',
  },
});

const decisionQuestionTypeDescriptionMessages = defineMessages<{ noul: NoMessageValues; choice: NoMessageValues; score: NoMessageValues }>({
  noul: {
    id: 'schemaConstants.decisionQuestionTypeDescription.noul',
    defaultMessage: 'Returns the probability the statement is true. Optional true and false criteria.',
    description:
      'Explanation of the "Yes / no" question type of a decision model, shown with its name in the question type choice of the decision model editor.',
  },
  choice: {
    id: 'schemaConstants.decisionQuestionTypeDescription.choice',
    defaultMessage: 'Picks one of 2 to 255 named options, each with a description.',
    description:
      'Explanation of the "Choice" question type of a decision model, shown with its name in the question type choice of the decision model editor.',
  },
  score: {
    id: 'schemaConstants.decisionQuestionTypeDescription.score',
    defaultMessage: 'Rates against 2 to 10 ordered levels, lowest first.',
    description:
      'Explanation of the "Score" question type of a decision model, shown with its name in the question type choice of the decision model editor.',
  },
});

/** UI labels for the question types, and what each one's criteria are. */
export const DECISION_QUESTION_TYPE_OPTIONS: ReadonlyArray<{
  value: DecisionQuestionType;
  label: MessageDescriptor;
  description: MessageDescriptor;
}> = [
  { value: 'noul', label: decisionQuestionTypeMessages.noul, description: decisionQuestionTypeDescriptionMessages.noul },
  { value: 'choice', label: decisionQuestionTypeMessages.choice, description: decisionQuestionTypeDescriptionMessages.choice },
  { value: 'score', label: decisionQuestionTypeMessages.score, description: decisionQuestionTypeDescriptionMessages.score },
];
