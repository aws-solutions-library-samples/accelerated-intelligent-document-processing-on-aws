// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The outcome of a routing rule (or of a table's default outcome) as the editor holds it,
// and the actions it is stored as. An outcome holds at most one action:
//
// - `review_queue`: hold the document in a queue. The Review Routing step only.
// - `run_from`: end this run and run the document again from `start_at`, under `profile`
//   and/or with `overrides`. Any stage; one of `profile` and `overrides` is required.
// - `override`: change settings of steps that have not run yet, in this run. Hook stages
//   only. The server refuses it on save as not supported yet, so the editor shows it
//   unavailable (UNSUPPORTED_OUTCOME_KINDS) and refuses an outcome that holds one.
//
// No action means no review at the Review Routing step, and nothing at a hook point.
// What is checked here is what the editor can tell; the server checks a saved outcome
// again.
import { HOOK_ONLY_POLICY, hookOnlyFieldRule } from '../../utils/hook-only-policy';
import { PIPELINE_STEPS, REVIEW_ROUTING_STAGE, isHookStage, nextStepIndex } from './routing-stages';
import { ACTION_OVERRIDE, ACTION_REVIEW_QUEUE, ACTION_RUN_FROM, type OutcomeKind, type RoutingAction } from './routing-types';

/** The steps a `run_from` action can start at, in pipeline order. */
export const START_STEPS: readonly string[] = ['classification', 'extraction', 'assessment', 'policy_rule_validation'];

/** How the value of an override is entered and stored. */
export type OverrideValueKind = 'text' | 'ratio' | 'number' | 'count' | 'boolean';

export interface OverrideKey {
  /** The dotted configuration key. */
  key: string;
  /** The pipeline step whose setting it is. */
  step: string;
  kind: OverrideValueKind;
}

const modelKeys = (step: string, prefix: string, maxTokens: boolean): OverrideKey[] => [
  { key: `${prefix}.model`, step, kind: 'text' },
  { key: `${prefix}.temperature`, step, kind: 'ratio' },
  { key: `${prefix}.top_p`, step, kind: 'ratio' },
  { key: `${prefix}.top_k`, step, kind: 'number' },
  ...(maxTokens ? [{ key: `${prefix}.max_tokens`, step, kind: 'count' as const }] : []),
];

/**
 * The settings an override can change, by step, as idp_common/config/models.py names
 * them: the model and inference settings of classification (its combined strategy),
 * extraction, assessment (`extraction.confidence`) and summarization, and whether
 * summarization runs. Extraction has no `max_tokens`. Assessment is switched off through
 * its mode, not `enabled`, so it is not offered.
 */
export const OVERRIDE_KEYS: readonly OverrideKey[] = [
  ...modelKeys('classification', 'classification.combined.llm', true),
  ...modelKeys('extraction', 'extraction', false),
  ...modelKeys('assessment', 'extraction.confidence', false),
  ...modelKeys('summarization', 'summarization', true),
  { key: 'summarization.enabled', step: 'summarization', kind: 'boolean' },
];

export const overrideKey = (key: string): OverrideKey | undefined => OVERRIDE_KEYS.find((entry) => entry.key === key);

/** One override as the editor holds it: the value as typed. */
export interface OverrideRow {
  key: string;
  value: string;
}

/** What the outcome editor holds. Each kind keeps its fields while another kind is chosen. */
export interface OutcomeDraft {
  kind: OutcomeKind;
  queue: string;
  startAt: string;
  profile: string;
  overrides: OverrideRow[];
}

const KNOWN_TYPES: readonly string[] = [ACTION_REVIEW_QUEUE, ACTION_RUN_FROM, ACTION_OVERRIDE];
const KIND_OF_TYPE: Readonly<Record<string, OutcomeKind>> = {
  [ACTION_REVIEW_QUEUE]: 'queue',
  [ACTION_RUN_FROM]: 'run_from',
  [ACTION_OVERRIDE]: 'override',
};

const valueText = (value: unknown): string => {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return value === undefined || value === null ? '' : JSON.stringify(value);
};

const rowsOf = (overrides: unknown): OverrideRow[] =>
  overrides && typeof overrides === 'object' && !Array.isArray(overrides)
    ? Object.entries(overrides).map(([key, value]) => ({ key, value: valueText(value) }))
    : [];

/** The outcome of a list of actions: its first action of a known type, or no action. */
export const outcomeOf = (actions: readonly RoutingAction[]): OutcomeDraft => {
  const action = actions.find((entry) => KNOWN_TYPES.includes(entry.type));
  return {
    kind: action ? KIND_OF_TYPE[action.type] : 'no_review',
    queue: action?.type === ACTION_REVIEW_QUEUE ? (action.queue ?? '') : '',
    startAt: action?.type === ACTION_RUN_FROM ? (action.start_at ?? '') : '',
    profile: action?.type === ACTION_RUN_FROM ? (action.profile ?? '') : '',
    overrides: action && action.type !== ACTION_REVIEW_QUEUE ? rowsOf(action.overrides) : [],
  };
};

/** Why an override's value cannot be stored, as a message key. */
export type OverrideValueProblem = 'required' | 'ratio' | 'number' | 'count' | 'boolean' | 'hookOnly';

/** An override's value as stored, or why it cannot be. A key outside the allowlist keeps its text. */
export const parseOverrideValue = (key: string, text: string): { value: unknown } | { problem: OverrideValueProblem } => {
  const trimmed = text.trim();
  if (!trimmed) return { problem: 'required' };
  const kind = overrideKey(key)?.kind ?? 'text';
  if (kind === 'text') return { value: trimmed };
  if (kind === 'boolean') return trimmed === 'true' || trimmed === 'false' ? { value: trimmed === 'true' } : { problem: 'boolean' };
  const number = Number(trimmed);
  if (kind === 'ratio') return Number.isFinite(number) && number >= 0 && number <= 1 ? { value: number } : { problem: 'ratio' };
  if (kind === 'number') return Number.isFinite(number) && number >= 0 ? { value: number } : { problem: 'number' };
  return Number.isInteger(number) && number > 0 ? { value: number } : { problem: 'count' };
};

const overridesOf = (rows: readonly OverrideRow[]): Record<string, unknown> =>
  Object.fromEntries(
    rows
      .filter((row) => row.key)
      .map((row) => {
        const parsed = parseOverrideValue(row.key, row.value);
        // A value that cannot be stored is kept as typed, for the server to name.
        return [row.key, 'value' in parsed ? parsed.value : row.value];
      }),
  );

/** The actions an outcome is stored as. */
export const actionsOf = (draft: OutcomeDraft): RoutingAction[] => {
  if (draft.kind === 'queue') return draft.queue ? [{ type: ACTION_REVIEW_QUEUE, queue: draft.queue }] : [];
  if (draft.kind === 'override') return [{ type: ACTION_OVERRIDE, overrides: overridesOf(draft.overrides) }];
  if (draft.kind === 'run_from') {
    const overrides = overridesOf(draft.overrides);
    return [
      {
        type: ACTION_RUN_FROM,
        start_at: draft.startAt,
        ...(draft.profile ? { profile: draft.profile } : {}),
        ...(Object.keys(overrides).length > 0 ? { overrides } : {}),
      },
    ];
  }
  return [];
};

/** True when two outcomes are stored as the same actions. */
export const sameOutcome = (a: OutcomeDraft, b: OutcomeDraft): boolean => JSON.stringify(actionsOf(a)) === JSON.stringify(actionsOf(b));

/** The outcomes a table at this stage offers, in the order the editor lists them. */
export const outcomeKindsFor = (stage: string = REVIEW_ROUTING_STAGE): OutcomeKind[] =>
  isHookStage(stage) ? ['no_review', 'run_from', 'override'] : ['queue', 'no_review', 'run_from'];

/**
 * The outcomes the server does not carry out yet: a save refuses an `override` action as
 * "not supported yet". The editor lists them unavailable, with that reason.
 */
export const UNSUPPORTED_OUTCOME_KINDS: readonly OutcomeKind[] = ['override'];

export const outcomeSupported = (kind: OutcomeKind): boolean => !UNSUPPORTED_OUTCOME_KINDS.includes(kind);

/**
 * The steps a Blueprint mode profile can run a document again from. One call does OCR,
 * classification and extraction there, and there is no assessment step, so the server
 * refuses the other starts.
 */
export const BLUEPRINT_START_STEPS: readonly string[] = ['policy_rule_validation'];

/**
 * The steps a `run_from` action at this stage can start at: the step after the stage, or
 * an earlier one, and in Blueprint mode those of BLUEPRINT_START_STEPS only.
 */
export const startStepsFor = (stage: string = REVIEW_ROUTING_STAGE, blueprintMode = false): string[] => {
  const next = nextStepIndex(stage);
  return START_STEPS.filter((step) => PIPELINE_STEPS.indexOf(step) <= next && (!blueprintMode || BLUEPRINT_START_STEPS.includes(step)));
};

/**
 * The settings an outcome can override: for `run_from`, those of the steps from its
 * start step on; for `override`, those of the steps that run after the stage.
 */
export const overrideKeysFor = (draft: Pick<OutcomeDraft, 'kind' | 'startAt'>, stage: string = REVIEW_ROUTING_STAGE): OverrideKey[] => {
  const first = draft.kind === 'run_from' ? PIPELINE_STEPS.indexOf(draft.startAt) : nextStepIndex(stage);
  if (first < 0) return [...OVERRIDE_KEYS];
  return OVERRIDE_KEYS.filter((entry) => PIPELINE_STEPS.indexOf(entry.step) >= first);
};

/** What the editor knows of the profile whose routing is edited. */
export interface EditedProfile {
  /** Every model call of the profile goes through a LambdaHook. */
  hookOnly?: boolean;
  name?: string;
}

/**
 * True when an override of `key` can only be LambdaHook: a model setting, in a run under
 * a hook-only profile. A run under another profile follows that profile's rule, which
 * the server checks.
 */
export const overrideIsHookOnly = (draft: Pick<OutcomeDraft, 'kind' | 'profile'>, key: string, edited: EditedProfile): boolean =>
  Boolean(edited.hookOnly) &&
  (draft.kind === 'override' || !draft.profile || draft.profile === edited.name) &&
  hookOnlyFieldRule(key)?.kind === 'hookable';

/** What is wrong with one override row, as message keys. */
export interface OverrideRowProblems {
  key?: 'required' | 'notAllowed' | 'duplicate';
  value?: OverrideValueProblem;
}

/** What is wrong with an outcome, as message keys; empty when it can be kept. */
export interface OutcomeProblems {
  /** The outcome is not one a table at this stage can take, or not one the server carries out yet. */
  kind?: 'notHere' | 'notSupported';
  queue?: 'required';
  startAt?: 'required' | 'notHere' | 'notInBlueprintMode';
  /** A `run_from` action names neither a profile nor an override. */
  target?: 'profileOrOverrides';
  overrides?: 'required';
  rows: OverrideRowProblems[];
}

const rowProblems = (draft: OutcomeDraft, allowed: readonly OverrideKey[], edited: EditedProfile): OverrideRowProblems[] => {
  const rows = draft.overrides;
  const seen = new Map<string, number>();
  rows.forEach((row) => seen.set(row.key, (seen.get(row.key) ?? 0) + 1));
  return rows.map((row) => {
    const problems: OverrideRowProblems = {};
    if (!row.key) problems.key = 'required';
    else if (!allowed.some((entry) => entry.key === row.key)) problems.key = 'notAllowed';
    else if ((seen.get(row.key) ?? 0) > 1) problems.key = 'duplicate';
    const parsed = parseOverrideValue(row.key, row.value);
    if ('problem' in parsed) problems.value = parsed.problem;
    else if (parsed.value !== HOOK_ONLY_POLICY.lambdaHookModel && overrideIsHookOnly(draft, row.key, edited)) problems.value = 'hookOnly';
    return problems;
  });
};

export const outcomeProblems = (
  draft: OutcomeDraft,
  stage: string = REVIEW_ROUTING_STAGE,
  blueprintMode = false,
  edited: EditedProfile = {},
): OutcomeProblems => {
  const problems: OutcomeProblems = { rows: [] };
  if (!outcomeKindsFor(stage).includes(draft.kind)) problems.kind = 'notHere';
  else if (!outcomeSupported(draft.kind)) problems.kind = 'notSupported';
  if (draft.kind === 'queue' && !draft.queue) problems.queue = 'required';
  if (draft.kind === 'run_from') {
    if (!draft.startAt) problems.startAt = 'required';
    else if (!startStepsFor(stage).includes(draft.startAt)) problems.startAt = 'notHere';
    else if (!startStepsFor(stage, blueprintMode).includes(draft.startAt)) problems.startAt = 'notInBlueprintMode';
    if (!draft.profile && draft.overrides.length === 0) problems.target = 'profileOrOverrides';
  }
  if (draft.kind === 'override' && draft.overrides.length === 0) problems.overrides = 'required';
  if (draft.kind === 'run_from' || draft.kind === 'override') problems.rows = rowProblems(draft, overrideKeysFor(draft, stage), edited);
  return problems;
};

/** True when an outcome has no problem. */
export const outcomeValid = (problems: OutcomeProblems): boolean =>
  !problems.kind &&
  !problems.queue &&
  !problems.startAt &&
  !problems.target &&
  !problems.overrides &&
  problems.rows.every((row) => !row.key && !row.value);
