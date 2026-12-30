// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The `routing` section of a configuration profile, as the Routing Rules tab edits it, and
// the catalogue of what a condition can test, with the stages each input has a value at.
// routing-inputs.json is generated from ROUTING_INPUTS in
// idp_common/config/routing_validation.py, and the built-in table from the system
// defaults, by scripts/generate_run_step_catalog.py (never edited by hand). The server validates a
// saved section again; nothing here decides what is valid.
import catalog from './routing-inputs.json';
import { REVIEW_ROUTING_STAGE, STAGES, isHookStage } from './routing-stages';

/**
 * The one choice an outcome offers in the editor: a review queue, no action (no review at
 * the Review Routing step), running the document again from a step, or overriding the
 * settings of later steps.
 */
export type OutcomeKind = 'queue' | 'no_review' | 'run_from' | 'override';

export interface RoutingCondition {
  input: string;
  path: string;
  aggregate: string;
  test: string;
}

/** One thing that happens to a document a routing rule matches. */
export interface RoutingAction {
  /** `review_queue`, `run_from` or `override`. */
  type: string;
  /** The review queue id, for a `review_queue` action. */
  queue?: string;
  /** The step a `run_from` action runs the document again from. */
  start_at?: string;
  /** The profile a `run_from` action runs the document again under; none keeps the profile. */
  profile?: string;
  /** Dotted configuration keys and their values, for a `run_from` or an `override` action. */
  overrides?: Record<string, unknown>;
}

export interface RoutingRule {
  id: string;
  label: string;
  enabled: boolean;
  conditions: RoutingCondition[];
  /** What happens to a matching document, in order; none means it is not reviewed. */
  actions: RoutingAction[];
  /** What the reviewer reads; `{placeholders}` take the document's values. */
  reason: string;
}

/** What happens to a document no routing rule matches. */
export interface RoutingDefaultOutcome {
  actions: RoutingAction[];
  reason: string;
}

export interface RoutingTable {
  id: string;
  /** The name shown for the table; none shows its id. Kept only when the profile has one. */
  label?: string;
  /** An off table is kept and not evaluated. None means on. */
  enabled?: boolean;
  stage: string;
  /** Where the table runs among the Lambda hooks of its hook point; lower runs first. None means 100. */
  order?: number;
  hit_policy: string;
  engine: string;
  rules: RoutingRule[];
  default_outcome: RoutingDefaultOutcome;
}

export interface RoutingConfig {
  tables: RoutingTable[];
  max_consecutive_placements: number;
}

/**
 * What an input's path names: a field of a class, a policy rule id, a policy type, a
 * class, or the feature id of an earlier hook and a key of its result.
 */
export type PathKind = '' | 'field' | 'policy_rule' | 'policy_type' | 'class' | 'hook_result';

export interface RoutingInput {
  name: string;
  /** string, number, boolean, or field (the type of the field the path names). */
  type: string;
  needs_path: boolean;
  is_list: boolean;
  path_kind: PathKind;
  path_optional: boolean;
  /** The values a guided control offers; empty when the value is free. */
  choices: string[];
  /** The stages a table can read the input at: a table after OCR has no extracted values. */
  stages: string[];
}

/** Every routing input, in the order the rule editor offers them. */
export const ROUTING_INPUTS: readonly RoutingInput[] = catalog.inputs.map((entry) => ({
  name: entry.name,
  type: entry.type,
  needs_path: entry.needs_path,
  is_list: entry.is_list,
  path_kind: entry.path_kind as PathKind,
  path_optional: entry.path_optional,
  choices: entry.choices,
  stages: entry.stages,
}));

export const AGGREGATES: readonly string[] = catalog.aggregates;
export const DEFAULT_AGGREGATE = 'any';
export const MAX_RULES: number = catalog.limits.max_rules;
export const MAX_CONDITIONS: number = catalog.limits.max_conditions;
/** The most bytes the label of a table or of a routing rule holds. */
export const MAX_LABEL_BYTES: number = catalog.limits.max_label_bytes;
/** The most bytes a reason holds, and the most placeholders. */
export const MAX_REASON_BYTES: number = catalog.limits.max_reason_bytes;
export const MAX_REASON_PLACEHOLDERS: number = catalog.limits.max_reason_placeholders;
export const RULE_ID_PATTERN = new RegExp(catalog.id_pattern);

/**
 * A scalar from the result of an earlier hook, at the same hook point or an earlier one.
 * Hook stages only. The server keeps the input out of the generated catalogue
 * (HOOK_ROUTING_INPUTS in routing_validation.py), so the editor adds it as the server
 * declares it; once the catalogue lists it, the catalogue's entry is used.
 */
export const HOOK_RESULT_INPUT: RoutingInput = {
  name: 'hook_result',
  type: 'scalar',
  needs_path: true,
  is_list: false,
  path_kind: 'hook_result',
  path_optional: false,
  choices: [],
  stages: STAGES.filter(isHookStage),
};
/**
 * A `hook_result` path: `<featureId>.<key>`, with dots for a key inside an object. The
 * server's HOOK_RESULT_PATH_PATTERN (routing_validation.py), written out here.
 */
export const HOOK_RESULT_PATH_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}(\.[A-Za-z0-9_][A-Za-z0-9_-]{0,63}){1,4}$/;

export const DEFAULT_QUEUE_ID = 'default';
export const ACTION_REVIEW_QUEUE = 'review_queue';
export const ACTION_RUN_FROM = 'run_from';
export const ACTION_OVERRIDE = 'override';
/** The reason placeholder that reads the profile's confidence threshold. */
export const CONFIDENCE_THRESHOLD = 'confidence_threshold';
export const BUILT_IN_PREFIX = 'builtin-';
export const MIN_PLACEMENTS = 1;
export const MAX_PLACEMENTS = 10;

/** The catalogue's inputs, and the hook result input after them while the catalogue lacks it. */
const EDITOR_INPUTS: readonly RoutingInput[] = ROUTING_INPUTS.some((input) => input.name === HOOK_RESULT_INPUT.name)
  ? ROUTING_INPUTS
  : [...ROUTING_INPUTS, HOOK_RESULT_INPUT];

export const routingInput = (name: string): RoutingInput | undefined => EDITOR_INPUTS.find((input) => input.name === name);

/**
 * The inputs a condition of a table at this stage can test, in the order the editor offers
 * them: those the catalogue says have a value there. A stage this editor does not know
 * offers the inputs of the Review Routing step, where a table runs by default.
 */
export const inputsForStage = (stage: string = REVIEW_ROUTING_STAGE): readonly RoutingInput[] => {
  const known = STAGES.includes(stage) ? stage : REVIEW_ROUTING_STAGE;
  return EDITOR_INPUTS.filter((input) => input.stages.includes(known));
};

export const isBuiltIn = (rule: Pick<RoutingRule, 'id'>): boolean => rule.id.startsWith(BUILT_IN_PREFIX);

/** The queue of the first `review_queue` action; empty when there is none (no review). */
export const queueOf = (actions: readonly RoutingAction[]): string =>
  actions.find((action) => action.type === ACTION_REVIEW_QUEUE)?.queue ?? '';

/** The actions that send a document to a queue; none for an empty queue (no review). */
export const withQueue = (queue: string): RoutingAction[] => (queue ? [{ type: ACTION_REVIEW_QUEUE, queue }] : []);

/** True for an input that reads a policy rule result. */
export const policyInput = (name: string): boolean => {
  const kind = routingInput(name)?.path_kind;
  return kind === 'policy_rule' || kind === 'policy_type';
};

/**
 * The placeholders of a reason, without their braces, in the order written. `{{` and
 * `}}` are literal braces. The server checks the grammar; this only finds what is there.
 */
export const reasonPlaceholders = (reason: string): string[] =>
  [...reason.matchAll(/\{\{|\}\}|\{([^{}]*)\}/g)].flatMap((match) => (match[1] === undefined ? [] : [match[1].trim()]));

/** The routing input a placeholder reads; none for a condition's value and the confidence threshold. */
export const placeholderInput = (placeholder: string): string | undefined =>
  placeholder === CONFIDENCE_THRESHOLD || /^condition_[1-9][0-9]?\.value$/.test(placeholder) ? undefined : placeholder.split(':')[0].trim();

/** True when a condition of the routing rule, or a placeholder of its reason, reads a policy rule result. */
export const readsPolicyResult = (rule: Pick<RoutingRule, 'conditions' | 'reason'>): boolean =>
  rule.conditions.some((condition) => policyInput(condition.input)) ||
  reasonPlaceholders(rule.reason).some((placeholder) => policyInput(placeholderInput(placeholder) ?? ''));

const asRecord = (value: unknown): Record<string, unknown> =>
  value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};

/** The text of a number, as the configuration API returns a stored number: `20`, `-1`, `0.2`, `1E+3`. */
const NUMBER_TEXT = /^-?\d+(\.\d+)?([eE][-+]?\d+)?$/;

/**
 * A number read from the configuration: a number, or the text of one, since the
 * configuration API can return a stored number as its text (`"20"`). None for anything
 * else. The value is written back as a number.
 */
const asNumber = (value: unknown): number | undefined => {
  const number = typeof value === 'string' && NUMBER_TEXT.test(value.trim()) ? Number(value) : value;
  return typeof number === 'number' && Number.isFinite(number) ? number : undefined;
};

// An override value that is the text of a number is read as the number: the
// configuration API can return a stored number as its text, and the server refuses text
// for a number setting. No override setting takes a number's text (the text settings are
// model ids). Other values are kept as read.
const asOverrides = (value: unknown): unknown =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? Object.fromEntries(Object.entries(value).map(([key, item]) => [key, typeof item === 'string' ? (asNumber(item) ?? item) : item]))
    : value;

// Every key of an action is kept, and its type is kept as read, so an action this editor
// does not know is saved as it was and the server says what is wrong with it. A review
// queue action always has a queue; another action keeps the queue it was read with.
const asActions = (value: unknown): RoutingAction[] =>
  (Array.isArray(value) ? value : []).map((entry) => {
    const read = asRecord(entry);
    const action = 'overrides' in read ? { ...read, overrides: asOverrides(read.overrides) } : read;
    const type = typeof action.type === 'string' ? action.type : ACTION_REVIEW_QUEUE;
    const queue = typeof action.queue === 'string' ? action.queue : '';
    return type === ACTION_REVIEW_QUEUE || 'queue' in action ? { ...action, type, queue } : { ...action, type };
  });

const asDefaultOutcome = (value: unknown): RoutingDefaultOutcome => {
  const outcome = asRecord(value);
  return { actions: asActions(outcome.actions), reason: typeof outcome.reason === 'string' ? outcome.reason : '' };
};

const asRule = (value: unknown): RoutingRule => {
  const rule = asRecord(value);
  return {
    id: typeof rule.id === 'string' ? rule.id : '',
    label: typeof rule.label === 'string' ? rule.label : '',
    enabled: rule.enabled !== false,
    conditions: (Array.isArray(rule.conditions) ? rule.conditions : []).map((entry) => {
      const condition = asRecord(entry);
      return {
        input: typeof condition.input === 'string' ? condition.input : '',
        path: typeof condition.path === 'string' ? condition.path : '',
        aggregate: typeof condition.aggregate === 'string' && condition.aggregate ? condition.aggregate : DEFAULT_AGGREGATE,
        test: typeof condition.test === 'string' ? condition.test : '',
      };
    }),
    actions: asActions(rule.actions),
    reason: typeof rule.reason === 'string' ? rule.reason : '',
  };
};

const asTable = (value: unknown): RoutingTable => {
  const table = asRecord(value);
  const order = asNumber(table.order);
  return {
    id: typeof table.id === 'string' && table.id ? table.id : catalog.builtin_table.id,
    // The new settings are kept only when the profile has them, so a profile that has
    // none saves as it was read.
    ...(typeof table.label === 'string' ? { label: table.label } : {}),
    ...(typeof table.enabled === 'boolean' ? { enabled: table.enabled } : {}),
    stage: typeof table.stage === 'string' && table.stage ? table.stage : REVIEW_ROUTING_STAGE,
    ...(order === undefined ? {} : { order }),
    hit_policy: typeof table.hit_policy === 'string' && table.hit_policy ? table.hit_policy : 'FIRST',
    engine: typeof table.engine === 'string' && table.engine ? table.engine : 'builtin',
    // A table that names no rules holds the built-in ones, as on the server; an empty list
    // is a table an Admin emptied.
    rules: (Array.isArray(table.rules) ? table.rules : catalog.builtin_table.rules).map(asRule),
    default_outcome: asDefaultOutcome(table.default_outcome),
  };
};

/**
 * The routing section of a configuration as the tab's value, with its tables in the
 * order the profile holds them. A configuration with none (or with something that is
 * not a section) reads as no table: the Review Routing step then runs the built-in
 * routing rules, and an empty table written there would switch them off.
 */
export const readRouting = (value: unknown): RoutingConfig => {
  const section = asRecord(value);
  const tables = Array.isArray(section.tables) ? section.tables : [];
  const placements = asNumber(section.max_consecutive_placements) ?? Number.NaN;
  return {
    tables: tables.map(asTable),
    max_consecutive_placements: Number.isInteger(placements) && placements >= MIN_PLACEMENTS ? placements : 3,
  };
};

/** The first table of a routing section that has one, such as a section read from a DMN file. */
export const tableOf = (routing: RoutingConfig): RoutingTable => routing.tables[0];

/** The section with the routing rules of one table replaced (the first, by default). */
export const withRules = (routing: RoutingConfig, rules: RoutingRule[], index = 0): RoutingConfig => ({
  ...routing,
  tables: routing.tables.map((table, position) => (position === index ? { ...table, rules } : table)),
});

/** The routing rules the Review Routing step runs for a section that has no table there. */
export const BUILT_IN_RULES: readonly RoutingRule[] = catalog.builtin_table.rules.map(asRule);

/**
 * The rules of a section's table at the Review Routing step (the enabled one, else the
 * first there), or the built-in ones when it has none, as the server runs.
 */
const reviewRoutingRules = (routing: RoutingConfig): readonly RoutingRule[] => {
  const atStep = routing.tables.filter((table) => table.stage === REVIEW_ROUTING_STAGE);
  return (atStep.find((table) => table.enabled !== false) ?? atStep[0])?.rules ?? BUILT_IN_RULES;
};

/** The built-in routing rules of `default`'s table that a table does not have, in their order. */
export const missingBuiltInRules = (table: Pick<RoutingTable, 'rules'>, defaults: unknown): RoutingRule[] => {
  const present = new Set(table.rules.map((rule) => rule.id));
  return reviewRoutingRules(readRouting(defaults)).filter((rule) => isBuiltIn(rule) && !present.has(rule.id));
};

/**
 * What the server refused about the routing section, out of the error a failed save
 * reports: its message for a routing table starts by naming the table, and its message
 * about the section as a whole starts with "The routing section". `null` for any other
 * error, and for none.
 */
export const routingRefusal = (saveError: string | null | undefined): string | null => {
  const message = (saveError ?? '').replace(/^Error:\s*/, '');
  return message.startsWith("Routing table '") || message.startsWith('The routing section ') ? message : null;
};

/** The id of the table a refusal names, when it names one. */
export const refusedTableId = (refusal: string | null | undefined): string | undefined =>
  /^Routing table '([^']*)'/.exec(refusal ?? '')?.[1];

/** The id of the rule a refusal names, when it names one. */
export const refusedRuleId = (refusal: string | null | undefined): string | undefined =>
  /^Routing table '[^']*', rule '([^']+)'/.exec(refusal ?? '')?.[1];
