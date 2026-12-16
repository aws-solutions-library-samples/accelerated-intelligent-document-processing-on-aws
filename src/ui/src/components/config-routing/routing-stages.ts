// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// When a routing table runs: its `stage`. Three stages are hook points, where the table
// runs among the Lambda hooks of a step's `postHook` list, placed by its `order`. The
// fourth is the Review Routing step, which runs one table after policy rule validation
// and ignores `order`. The server checks a saved stage again; nothing here decides what
// is valid.

export const STAGE_POST_OCR = 'post_ocr';
export const STAGE_POST_CLASSIFICATION = 'post_classification';
export const STAGE_POST_RULE_VALIDATION = 'post_rule_validation';
/** Today's Review Routing step. At most one enabled table runs here. */
export const REVIEW_ROUTING_STAGE = 'after_policy_rule_validation';

/** The stages a table can run at, in run order. */
export const STAGES: readonly string[] = [STAGE_POST_OCR, STAGE_POST_CLASSIFICATION, STAGE_POST_RULE_VALIDATION, REVIEW_ROUTING_STAGE];

/** The stages that are hook points, with the configuration section whose `postHook` list each runs among. */
export const HOOK_SECTIONS: Readonly<Record<string, string>> = {
  [STAGE_POST_OCR]: 'ocr',
  [STAGE_POST_CLASSIFICATION]: 'classification',
  [STAGE_POST_RULE_VALIDATION]: 'rule_validation',
};

/** The stages Blueprint mode reaches: it has no OCR or classification step of its own. */
export const BLUEPRINT_STAGES: readonly string[] = [STAGE_POST_RULE_VALIDATION, REVIEW_ROUTING_STAGE];

export const isHookStage = (stage: string): boolean => stage in HOOK_SECTIONS;

/** The hook stage of a `<section>.postHook` list path; none for any other path. */
export const hookStageOfPath = (path: string): string | undefined =>
  Object.keys(HOOK_SECTIONS).find((stage) => `${HOOK_SECTIONS[stage]}.postHook` === path);

/**
 * The pipeline steps a rule's actions can name, in pipeline order: the steps a run can
 * start again at (`run_from`), and the steps whose settings an override changes.
 */
export const PIPELINE_STEPS: readonly string[] = ['classification', 'extraction', 'assessment', 'policy_rule_validation', 'summarization'];

/** The first pipeline step that runs after a stage. */
const NEXT_STEP: Readonly<Record<string, string>> = {
  [STAGE_POST_OCR]: 'classification',
  [STAGE_POST_CLASSIFICATION]: 'extraction',
  [STAGE_POST_RULE_VALIDATION]: 'summarization',
  [REVIEW_ROUTING_STAGE]: 'summarization',
};

/** The position of the first step that runs after a stage; the end for a stage this editor does not know. */
export const nextStepIndex = (stage: string): number => {
  const next = NEXT_STEP[stage];
  return next ? PIPELINE_STEPS.indexOf(next) : PIPELINE_STEPS.length;
};
