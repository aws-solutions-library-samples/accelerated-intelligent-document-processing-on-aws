// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Hook-only configuration profiles (`model_routing.require_lambda_hook`), as the web UI
 * applies them.
 *
 * Every rule here is read from `constants/hook-only-policy.json`, which
 * `scripts/generate_hook_only_policy.py` writes from `idp_common.config.hook_only` and
 * the coverage inventory it is derived from. So the Configuration page, the save-time
 * check and the coverage test cannot disagree as hook support grows: a setting the
 * library learns to hook, a feature it refuses or an option it rejects reaches the UI
 * by regenerating the file, with no list to keep here.
 *
 * The UI only offers what the server accepts. It does not repeat the save check: the
 * server refuses a hook-only profile that selects anything with no hook path, naming
 * each setting, and the refusal is shown as the save's error.
 */
import policyJson from '../constants/hook-only-policy.json';

export interface HookOnlyPolicy {
  /** The dotted setting that makes a profile hook-only. */
  setting: string;
  /** The model id that sends a call to the LambdaHook. */
  lambdaHookModel: string;
  /** Model settings that can use the hook, keyed by dotted path. */
  hookableSettings: Record<string, { hookField: string; step: string }>;
  /** Class-schema keys that name a model and can use the hook. */
  hookableSchemaKeys: string[];
  /** Hookable settings for which an empty value calls no Bedrock model, so a hook-only profile may leave them blank. */
  emptyAllowed: string[];
  /** Model settings with no hook path, and what a hook-only profile does about each. */
  uncoveredSettings: Record<string, { kind: string; reason: string; ref: string }>;
  /** Features refused while the active profile is hook-only, keyed by feature key. */
  refusedFeatures: Record<string, { name: string; settings: string[] }>;
  /** Options a hook-only profile cannot select, keyed by option key. */
  rejectedOptions: Record<string, { setting: string; values: unknown[]; reason: string }>;
}

export const HOOK_ONLY_POLICY: HookOnlyPolicy = policyJson as HookOnlyPolicy;

/** The feature keys the UI gates. Each one is a `refusedFeatures` key of the policy. */
export type HookOnlyFeature =
  | 'quick_start'
  | 'agent_companion_chat'
  | 'error_analyzer'
  | 'multi_document_discovery'
  | 'knowledge_base_query'
  | 'workflow_agent_steps';

// Pydantic's spellings, as the backend's `flag_is_true` reads them: a stored flag can
// arrive as a string after a YAML or DynamoDB round-trip, where "false" is truthy.
const TRUE_SPELLINGS = ['true', 'yes', 'on', '1', 't', 'y'];

/** A configuration value compared the way the backend compares it (booleans after `flag_is_true`). */
const sameValue = (actual: unknown, expected: unknown): boolean => {
  if (typeof expected === 'boolean') return flagIsTrue(actual) === expected;
  // Strings case- and space-insensitively, as the backend's rules read them
  // (`ocr.backend: BDA` runs Bedrock Data Automation).
  if (typeof actual === 'string' && typeof expected === 'string') {
    return actual.trim().toLowerCase() === expected.trim().toLowerCase();
  }
  return actual === expected;
};

export const flagIsTrue = (raw: unknown): boolean => {
  if (typeof raw === 'boolean') return raw;
  if (typeof raw === 'number') return raw === 1;
  if (typeof raw === 'string') return TRUE_SPELLINGS.includes(raw.trim().toLowerCase());
  return false;
};

const valueAt = (values: Record<string, unknown> | null | undefined, path: string): unknown =>
  path
    .split('.')
    .reduce<unknown>((acc, key) => (acc && typeof acc === 'object' ? (acc as Record<string, unknown>)[key] : undefined), values);

/** Whether a profile's values make it hook-only. */
export const isHookOnlyProfile = (values: Record<string, unknown> | null | undefined, policy: HookOnlyPolicy = HOOK_ONLY_POLICY): boolean =>
  flagIsTrue(valueAt(values, policy.setting));

/**
 * What a hook-only profile does about one setting of the Configuration page:
 *
 * - `refused_feature`: the setting belongs to a feature that is turned off while a
 *   hook-only profile is active, so it is disabled. This wins over `hookable`, because
 *   the server does not check a refused feature's settings on save.
 * - `hookable`: a model setting that can use the hook, so only LambdaHook is offered.
 * - `rejected_option`: some of the setting's values have no hook path and are not offered.
 *
 * `null` for every other setting, which a hook-only profile leaves alone (an
 * `uncoveredSettings` entry of another kind, `no_model_call`, among them).
 */
export type HookOnlyFieldRule =
  | { kind: 'refused_feature'; feature: string }
  | { kind: 'hookable'; emptyAllowed: boolean }
  | { kind: 'rejected_option'; option: string; values: unknown[] };

export const hookOnlyFieldRule = (path: string, policy: HookOnlyPolicy = HOOK_ONLY_POLICY): HookOnlyFieldRule | null => {
  const uncovered = policy.uncoveredSettings[path];
  if (uncovered?.kind === 'refused_feature') return { kind: 'refused_feature', feature: uncovered.ref };
  const owner = Object.entries(policy.refusedFeatures).find(([, feature]) => feature.settings.includes(path));
  if (owner) return { kind: 'refused_feature', feature: owner[0] };
  if (Object.prototype.hasOwnProperty.call(policy.hookableSettings, path))
    return { kind: 'hookable', emptyAllowed: (policy.emptyAllowed ?? []).includes(path) };
  const rejected = Object.entries(policy.rejectedOptions).find(([, option]) => option.setting === path);
  if (rejected) return { kind: 'rejected_option', option: rejected[0], values: rejected[1].values };
  return null;
};

/** Whether `value` is one of a rejected option's values. */
export const isRejectedValue = (rule: HookOnlyFieldRule | null, value: unknown): boolean =>
  rule?.kind === 'rejected_option' && rule.values.some((expected) => sameValue(value, expected));

/** Whether a class-schema key names a model that a hook-only profile restricts to LambdaHook. */
export const isHookableSchemaKey = (key: string, policy: HookOnlyPolicy = HOOK_ONLY_POLICY): boolean =>
  policy.hookableSchemaKeys.includes(key);
