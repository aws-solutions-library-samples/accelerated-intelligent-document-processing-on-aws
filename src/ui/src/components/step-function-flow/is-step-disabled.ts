// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Whether a step of an execution was switched off in the configuration the document was
// processed with. Such a step is still entered by the workflow and does no work, so the
// step viewer greys it out. The viewer, its diagram and its details panel share this one
// answer.

/** The parts of a merged configuration that switch a processing step on or off. */
export interface StepConfig {
  summarization?: { enabled?: boolean };
  // v0.6: confidence enablement lives under extraction.confidence; the slim
  // assessment carrier still exposes `enabled` for the step itself.
  extraction?: { confidence?: { enabled?: boolean } };
  assessment?: { enabled?: boolean };
  evaluation?: { enabled?: boolean };
  // Policy rule validation runs when it is not switched off and the configuration has a policy.
  rule_validation?: { enabled?: boolean };
  policy_classes?: unknown[];
  // Review Routing.
  hitl?: { enabled?: boolean };
}

/** What the state names of the policy rule validation step start with (PolicyClassificationStep and the two after it). */
const POLICY_STATE_PREFIX = 'policy';
/** The state that does Review Routing. */
const ROUTING_STATE = 'routingstep';

/** True when the configuration switches off the step a state of this name does. */
export const isStepDisabled = (stepName: string, config: StepConfig | null | undefined): boolean => {
  if (!config) return false;

  const stepNameLower = stepName.toLowerCase();
  // A state name as the workflow has it, however the viewer spaces it.
  const stateName = stepNameLower.replace(/\s+/g, '');

  // The policy rule validation states: switched off, or with no policy to validate against
  if (stateName.startsWith(POLICY_STATE_PREFIX)) {
    return config.rule_validation?.enabled === false || (Array.isArray(config.policy_classes) && config.policy_classes.length === 0);
  }

  // Review Routing
  if (stateName === ROUTING_STATE) {
    return config.hitl?.enabled === false;
  }

  // Check if this is a summarization step
  if (stepNameLower.includes('summarization') || stepNameLower.includes('summary')) {
    return config.summarization?.enabled === false;
  }

  // Check if this is an assessment step
  if (stepNameLower.includes('assessment') || stepNameLower.includes('assess')) {
    return (config.extraction?.confidence?.enabled ?? config.assessment?.enabled) === false;
  }

  // Check if this is an evaluation step
  if (stepNameLower.includes('evaluation') || stepNameLower.includes('evaluate')) {
    return config.evaluation?.enabled === false;
  }

  return false;
};

// ---------------------------------------------------------------------------------------
// Whether each optional step does its work for a configuration, by step id: the rule of
// `idp_common.config.feature_flags.step_enabled`, which the run plan and the steps
// themselves read. The configuration page's Workflow tab draws a profile with it.
//
// It differs from `isStepDisabled` above on purpose. That one greys out the states of a
// run that happened, and reads only a switch that is plainly off. This one answers for a
// profile, as the backend does: a flag can be a string after a YAML or DynamoDB round
// trip, confidence is off when its mode is `off`, and Review Routing is off unless
// `hitl.enabled` says on.
// ---------------------------------------------------------------------------------------

/** The optional steps, by the step ids of `idp_common.run_plan`. */
export type OptionalStepId = 'assessment' | 'policy_rule_validation' | 'review_routing' | 'summarization' | 'evaluation';

// Pydantic's spellings, as `idp_common.config.flags.flag_is_true` reads them.
const TRUE_STRINGS = ['true', 'yes', 'on', '1', 't', 'y'];
const FALSE_STRINGS = ['false', 'no', 'off', '0', 'f', 'n'];

/**
 * A flag as `idp_common.config.flags.flag_is_true` reads it: absent is `whenAbsent`, a
 * number is non-zero, and a string is one of Pydantic's spellings. An unrecognised value
 * is `whenAbsent` too, so a typo does not switch anything on.
 */
export const flagIsTrue = (value: unknown, whenAbsent: boolean): boolean => {
  if (value === undefined || value === null) return whenAbsent;
  if (typeof value === 'boolean') return value;
  if (typeof value === 'number') return value !== 0;
  if (typeof value === 'string') {
    const spelling = value.trim().toLowerCase();
    if (TRUE_STRINGS.includes(spelling)) return true;
    if (FALSE_STRINGS.includes(spelling)) return false;
  }
  return whenAbsent;
};

const section = (config: unknown, name: string): Record<string, unknown> => {
  const value = config && typeof config === 'object' ? (config as Record<string, unknown>)[name] : undefined;
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
};

/** `confidence_enabled`: off when its switch is off or its mode is `off`. */
const confidenceEnabled = (config: unknown): boolean => {
  const confidence = section(section(config, 'extraction'), 'confidence');
  if (!flagIsTrue(confidence.enabled, true)) return false;
  return (
    String(confidence.mode ?? '')
      .trim()
      .toLowerCase() !== 'off'
  );
};

/** `policy_rule_validation_enabled`: on unless switched off, and only with a policy to validate against. */
const policyRuleValidationEnabled = (config: unknown): boolean => {
  if (!config || typeof config !== 'object') return false;
  if (!flagIsTrue(section(config, 'rule_validation').enabled, true)) return false;
  const policies = (config as Record<string, unknown>).policy_classes;
  return Array.isArray(policies) && policies.length > 0;
};

/** Whether each optional step does its work for `config`, by step id. */
export const stepEnabled = (config: unknown): Record<OptionalStepId, boolean> => ({
  assessment: confidenceEnabled(config),
  policy_rule_validation: policyRuleValidationEnabled(config),
  review_routing: flagIsTrue(section(config, 'hitl').enabled, false),
  summarization: flagIsTrue(section(config, 'summarization').enabled, true),
  evaluation: flagIsTrue(section(config, 'evaluation').enabled, true),
});
