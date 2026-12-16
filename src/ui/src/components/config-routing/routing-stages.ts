// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// When a routing table runs: its `stage`. Four stages are hook points. At three of them
// the table runs among the Lambda hooks of a step's `postHook` list, placed by its
// `order`. The fourth, after extraction, runs once per document after the section map,
// apart from the per-section `extraction.postHook` Lambda hooks, and ignores `order`. The
// last stage is the Review Routing step, which runs one table after policy rule validation
// and ignores `order` too. The server checks a saved stage again; nothing here decides
// what is valid.

export const STAGE_POST_OCR = 'post_ocr';
export const STAGE_POST_CLASSIFICATION = 'post_classification';
/** Once per document, after extraction and assessment of the sections, before policy rule validation. */
export const STAGE_POST_EXTRACTION = 'post_extraction';
export const STAGE_POST_RULE_VALIDATION = 'post_rule_validation';
/** Today's Review Routing step. At most one enabled table runs here. */
export const REVIEW_ROUTING_STAGE = 'after_policy_rule_validation';

/** The stages a table can run at, in run order. */
export const STAGES: readonly string[] = [
  STAGE_POST_OCR,
  STAGE_POST_CLASSIFICATION,
  STAGE_POST_EXTRACTION,
  STAGE_POST_RULE_VALIDATION,
  REVIEW_ROUTING_STAGE,
];

/** The hook points whose tables run among a step's Lambda hooks, placed by order, with that step's configuration section. */
const ORDERED_HOOK_SECTIONS: Readonly<Record<string, string>> = {
  [STAGE_POST_OCR]: 'ocr',
  [STAGE_POST_CLASSIFICATION]: 'classification',
  [STAGE_POST_RULE_VALIDATION]: 'rule_validation',
};

/** The hook points, with the configuration section whose `postHook` list shows their tables. */
const HOOK_SECTIONS: Readonly<Record<string, string>> = { ...ORDERED_HOOK_SECTIONS, [STAGE_POST_EXTRACTION]: 'extraction' };

/** The stages Blueprint mode reaches: it has no OCR, classification or extraction step of its own. */
export const BLUEPRINT_STAGES: readonly string[] = [STAGE_POST_RULE_VALIDATION, REVIEW_ROUTING_STAGE];

/** True for a hook point: a stage other than the Review Routing step. Its tables can override settings and read hook results. */
export const isHookStage = (stage: string): boolean => stage in HOOK_SECTIONS;

/** True for a hook point whose tables run among the step's Lambda hooks, placed by their order. */
export const usesOrder = (stage: string): boolean => stage in ORDERED_HOOK_SECTIONS;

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
  [STAGE_POST_EXTRACTION]: 'policy_rule_validation',
  [STAGE_POST_RULE_VALIDATION]: 'summarization',
  [REVIEW_ROUTING_STAGE]: 'summarization',
};

/** The position of the first step that runs after a stage; the end for a stage this editor does not know. */
export const nextStepIndex = (stage: string): number => {
  const next = NEXT_STEP[stage];
  return next ? PIPELINE_STEPS.indexOf(next) : PIPELINE_STEPS.length;
};
