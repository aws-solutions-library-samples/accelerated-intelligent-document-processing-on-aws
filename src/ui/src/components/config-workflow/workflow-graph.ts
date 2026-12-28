// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What happens to a document under a configuration profile, as a graph the Workflow tab
// draws. `buildWorkflowGraph` reads the profile's form values and nothing else.
//
// The steps are in the order the state machine runs them
// (patterns/unified/statemachine/workflow.asl.json). Pipeline mode runs OCR,
// classification, then extraction and assessment for each section. Blueprint mode runs
// one step on the blueprint service instead. Both modes then share policy rule
// validation, Review Routing, summarization and evaluation. The preprocessing hook runs
// first and the postprocessing hook last; the hooks of a `<step>.postHook` list run right
// after that step.
//
// An optional step is on or off by `stepEnabled`, the rule of
// idp_common.config.feature_flags.step_enabled. A step, hook, routing table or routing rule
// that is off is left out, unless the caller asks for disabled items too. Then it is kept
// in its place and marked disabled. A hook after a step that is off still runs, as the
// state machine runs it.
//
// Routing tables are read generically from `routing.tables`. The table at
// `after_policy_rule_validation` is the Review Routing step. A table at `post_ocr`,
// `post_classification` or `post_rule_validation` is drawn as a decision among that step's
// hooks, ordered by `order`. A table at `post_extraction` runs once for the document, so
// it is drawn after the per-section steps and before policy rule validation. A table at a
// stage this view does not know is listed in `notDrawn`. A field this file does not read
// is ignored, so a newer configuration still draws. A rule that runs the document again
// has an edge back to its start step, and a rule that overrides settings an edge to each
// later step whose settings it changes.
import { defineMessages, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';

import { conditionText } from '../config-routing/RoutingConditionsEditor';
import { overrideKey } from '../config-routing/routing-actions';
import type { RoutingCondition } from '../config-routing/routing-types';
import { stepMessage } from '../run-plan/StartStepPicker';
import { flagIsTrue, stepEnabled } from '../step-function-flow/is-step-disabled';
import { blueprintService, blueprintServiceName, usesAwsBlueprints } from '../../utils/blueprint-mode';

/** Text the diagram shows, formatted in the UI's language when it is drawn. */
export type WorkflowText = (intl: IntlShape) => string;

export type WorkflowNodeKind = 'terminal' | 'step' | 'hook' | 'decision' | 'rule' | 'queue';

/** What clicking a node opens: a section of Processing Settings, or the Routing Rules tab. */
export type WorkflowTarget = { kind: 'settings'; section: string | null } | { kind: 'routing'; tableId: string; ruleId?: string };

export interface WorkflowNode {
  id: string;
  kind: WorkflowNodeKind;
  title: WorkflowText;
  /** The lines under the title: the step's main setting, at most two. */
  details: WorkflowText[];
  /** For a row of a routing table: where a matching document goes. */
  outcome?: WorkflowText;
  /** Off in this profile. Only drawn when disabled items are asked for. */
  disabled: boolean;
  /** Drawn wider than a step: the blueprint step, whose name is a service name, and Apply Review Changes, whose name is long in French. */
  wide?: boolean;
  /** Drawn taller than a row, with its text wrapped: the hold conditions, whose text is long. */
  tall?: boolean;
  target?: WorkflowTarget;
}

/**
 * - `flow`: the main line, from a step to the next.
 * - `table`: from a routing table to its first row, and from a row to the next.
 * - `queue`: from a row of a routing table to the review queue it sends a document to.
 * - `review`: from a queue to the reviewer, and the reviewer's decisions.
 * - `loop`: back into the main line after a review.
 * - `rerun`: from a row whose action runs the document again, to the step it starts at.
 * - `override`: from a row whose action overrides settings, to each step whose settings it
 *   changes. That step runs later in the same run.
 */
export type WorkflowEdgeKind = 'flow' | 'table' | 'queue' | 'review' | 'loop' | 'rerun' | 'override';

export interface WorkflowEdge {
  id: string;
  from: string;
  to: string;
  kind: WorkflowEdgeKind;
  label?: WorkflowText;
  disabled: boolean;
}

/** A routing table drawn as a column under its decision: its rows, in the order they are tried. */
export interface WorkflowColumn {
  decision: string;
  rows: string[];
}

export interface WorkflowGraph {
  mode: 'pipeline' | 'blueprint';
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  /** The main line, left to right. */
  main: string[];
  /** The nodes of the main line that run once for each section. */
  section: string[];
  columns: WorkflowColumn[];
  /** The review queues, each once, in the order a row first sends a document to them. */
  queues: string[];
  /** The review of a held document, when a routing table can hold one. */
  review: { reviewer: string; apply: string; rejected: string } | null;
  /** What the profile holds that runs but is not drawn, and why. */
  notDrawn: WorkflowText[];
}

export interface WorkflowOptions {
  /** Keep the steps, hooks, tables and rules that are off, marked disabled. */
  showDisabled: boolean;
  /**
   * The built-in routing rules, from the routing section of the system defaults. The
   * Review Routing step runs them when the profile has no table there; without them that
   * step is drawn with its default outcome only.
   */
  builtInRules?: readonly unknown[];
}

const messages = defineMessages<{
  upload: NoMessageValues;
  complete: NoMessageValues;
  rejected: NoMessageValues;
  ocr: NoMessageValues;
  ocrTextract: NoMessageValues;
  ocrBedrock: NoMessageValues;
  ocrBda: NoMessageValues;
  ocrTextractInsights: NoMessageValues;
  ocrNone: NoMessageValues;
  pageByPage: NoMessageValues;
  wholePacket: NoMessageValues;
  splitThenClassify: NoMessageValues;
  integratedConfidence: NoMessageValues;
  policies: { readonly count: number };
  blueprintDetail: NoMessageValues;
  disabled: NoMessageValues;
  hook: NoMessageValues;
  preprocessingHook: NoMessageValues;
  postprocessingHook: NoMessageValues;
  firstMatch: NoMessageValues;
  placements: { readonly count: number };
  routingTable: NoMessageValues;
  holdTitle: NoMessageValues;
  holdDetail: NoMessageValues;
  holdOutcome: NoMessageValues;
  ruleTitle: { readonly position: number; readonly label: string };
  everyDocument: NoMessageValues;
  defaultOutcome: NoMessageValues;
  defaultOutcomeDetail: NoMessageValues;
  toQueue: { readonly queue: string };
  toNoReview: NoMessageValues;
  toContinue: NoMessageValues;
  toRunFrom: { readonly step: string };
  toOverride: { readonly settings: string };
  toOther: { readonly type: string };
  overrideNoEffect: { readonly table: string; readonly row: string; readonly settings: string };
  onByRule: NoMessageValues;
  reviewQueue: NoMessageValues;
  reviewer: NoMessageValues;
  edgeNoReview: NoMessageValues;
  edgeAllMet: NoMessageValues;
  edgeNoMatch: NoMessageValues;
  edgeComplete: NoMessageValues;
  edgeReject: NoMessageValues;
  edgeSendBack: NoMessageValues;
  edgeSendBackBlueprint: NoMessageValues;
  edgeRunAgain: NoMessageValues;
  edgeProfile: { readonly profile: string };
  edgeOverrides: { readonly keys: string };
  edgeProfileOverrides: { readonly profile: string; readonly keys: string };
  unknownStage: { readonly table: string; readonly stage: string };
  notInBlueprintMode: { readonly name: string; readonly step: string };
}>({
  upload: {
    id: 'configuration.workflow.upload',
    defaultMessage: 'Upload',
    description: 'First node of the diagram on the Workflow tab of a configuration profile: a document is uploaded.',
  },
  complete: {
    id: 'configuration.workflow.complete',
    defaultMessage: 'Complete',
    description: 'Last node of the diagram on the Workflow tab: processing of the document is complete.',
  },
  rejected: {
    id: 'configuration.workflow.rejected',
    defaultMessage: 'Rejected',
    description: 'Node of the diagram on the Workflow tab where a document ends when its reviewer rejects it.',
  },
  ocr: {
    id: 'configuration.workflow.ocr',
    defaultMessage: 'OCR',
    description: 'Name of the OCR step in the diagram on the Workflow tab. OCR is optical character recognition.',
  },
  ocrTextract: {
    id: 'configuration.workflow.ocrTextract',
    defaultMessage: 'Textract',
    description: 'Under the OCR step on the Workflow tab: the step reads text with Amazon Textract. A product name.',
  },
  ocrBedrock: {
    id: 'configuration.workflow.ocrBedrock',
    defaultMessage: 'Bedrock model',
    description: 'Under the OCR step on the Workflow tab: the step reads text with a model on Amazon Bedrock.',
  },
  ocrBda: {
    id: 'configuration.workflow.ocrBda',
    defaultMessage: 'Bedrock Data Automation',
    description: 'Under the OCR step on the Workflow tab: the step reads text with Amazon Bedrock Data Automation. A product name.',
  },
  ocrTextractInsights: {
    id: 'configuration.workflow.ocrTextractInsights',
    defaultMessage: 'Textract Insights',
    description: 'Under the OCR step on the Workflow tab: the step reads text with Amazon Textract Insights. A product name.',
  },
  ocrNone: {
    id: 'configuration.workflow.ocrNone',
    defaultMessage: 'No text, page images only',
    description: 'Under the OCR step on the Workflow tab: the step reads no text and keeps the page images only.',
  },
  pageByPage: {
    id: 'configuration.workflow.pageByPage',
    defaultMessage: 'Page by page',
    description: 'Under the Classification step on the Workflow tab: each page is classified in its own call.',
  },
  wholePacket: {
    id: 'configuration.workflow.wholePacket',
    defaultMessage: 'Whole packet',
    description: 'Under the Classification step on the Workflow tab: the whole document is classified in one call.',
  },
  splitThenClassify: {
    id: 'configuration.workflow.splitThenClassify',
    defaultMessage: 'Split, then classify',
    description:
      'Under the Classification step on the Workflow tab: the document is split into sections first, then each section is classified.',
  },
  integratedConfidence: {
    id: 'configuration.workflow.integratedConfidence',
    defaultMessage: 'Scored in the extraction call',
    description: 'Under the Assessment step on the Workflow tab: confidence is scored by the extraction call, with no call of its own.',
  },
  policies: {
    id: 'configuration.workflow.policies',
    defaultMessage: '{count, plural, one {# policy} other {# policies}}',
    description: 'Under the Policy Rule Validation step on the Workflow tab. {count} is the number of policies of the profile.',
  },
  blueprintDetail: {
    id: 'configuration.workflow.blueprintDetail',
    defaultMessage: 'OCR, classification and extraction',
    description:
      'Under the Blueprint mode step on the Workflow tab, whose name is the AWS service it runs on: the step does OCR, classification and extraction in one.',
  },
  disabled: {
    id: 'configuration.workflow.disabled',
    defaultMessage: 'Disabled',
    description: 'Under a step, hook, routing table or routing rule on the Workflow tab that is off in this profile.',
  },
  hook: {
    id: 'configuration.workflow.hook',
    defaultMessage: 'Hook',
    description:
      'First line of a pipeline hook on the Workflow tab: a Lambda function that runs after a step. Its name, the feature that registered it, follows.',
  },
  preprocessingHook: {
    id: 'configuration.workflow.preprocessingHook',
    defaultMessage: 'Preprocessing hook',
    description: 'First line of the hook that runs before the first step, on the Workflow tab. Its name follows.',
  },
  postprocessingHook: {
    id: 'configuration.workflow.postprocessingHook',
    defaultMessage: 'Postprocessing hook',
    description: 'First line of the hook that runs after the last step, on the Workflow tab. Its name follows.',
  },
  firstMatch: {
    id: 'configuration.workflow.firstMatch',
    defaultMessage: 'First match decides',
    description: 'Under a routing table on the Workflow tab: the first routing rule whose conditions hold decides what happens.',
  },
  placements: {
    id: 'configuration.workflow.placements',
    defaultMessage: '{count, plural, one {At most # placement in a row} other {At most # placements in a row}}',
    description:
      'Under the Review Routing step on the Workflow tab. {count} is how many times in a row a document can be placed in a review queue.',
  },
  routingTable: {
    id: 'configuration.workflow.routingTable',
    defaultMessage: 'Routing table',
    description: 'Under a routing table that runs among the hooks of a step, on the Workflow tab. Its name is above.',
  },
  holdTitle: {
    id: 'configuration.workflow.holdTitle',
    defaultMessage: 'Hold conditions',
    description: 'First row under the Review Routing step on the Workflow tab: what must hold before any routing rule is tried.',
  },
  holdDetail: {
    id: 'configuration.workflow.holdDetail',
    defaultMessage: 'Review Routing on · Default queue on · not Test Studio',
    description:
      'Second line of the Hold conditions row on the Workflow tab: Review Routing is on in the profile, the Default review queue is on, and the document is not a Test Studio run.',
  },
  holdOutcome: {
    id: 'configuration.workflow.holdOutcome',
    defaultMessage: 'Not met → No review',
    description: 'Right of the Hold conditions row on the Workflow tab: when a hold condition is not met, the document is not reviewed.',
  },
  ruleTitle: {
    id: 'configuration.workflow.ruleTitle',
    defaultMessage: '{position, number} · {label}',
    description: 'A routing rule on the Workflow tab. {position} is its place in the table, from 1; {label} is its name.',
  },
  everyDocument: {
    id: 'configuration.workflow.everyDocument',
    defaultMessage: 'Any document',
    description: 'Under a routing rule with no conditions on the Workflow tab: the rule matches any document.',
  },
  defaultOutcome: {
    id: 'configuration.workflow.defaultOutcome',
    defaultMessage: 'Default outcome',
    description: 'Last row of a routing table on the Workflow tab: what happens when no routing rule matches.',
  },
  defaultOutcomeDetail: {
    id: 'configuration.workflow.defaultOutcomeDetail',
    defaultMessage: 'No routing rule matched',
    description: 'Under the Default outcome row of a routing table on the Workflow tab.',
  },
  toQueue: {
    id: 'configuration.workflow.toQueue',
    defaultMessage: '→ {queue}',
    description: 'Right of a routing rule on the Workflow tab: a matching document goes to this review queue. {queue} is the queue id.',
  },
  toNoReview: {
    id: 'configuration.workflow.toNoReview',
    defaultMessage: '→ No review',
    description: 'Right of a routing rule of the Review Routing step on the Workflow tab: a matching document is not reviewed.',
  },
  toContinue: {
    id: 'configuration.workflow.toContinue',
    defaultMessage: '→ Continue',
    description: 'Right of a routing rule that runs among the hooks of a step, on the Workflow tab: a matching document goes on.',
  },
  toRunFrom: {
    id: 'configuration.workflow.toRunFrom',
    defaultMessage: '→ Run again from {step}',
    description:
      'Right of a routing rule on the Workflow tab: a matching document is processed again from a step. {step} is the name of the step.',
  },
  toOverride: {
    id: 'configuration.workflow.toOverride',
    defaultMessage: '→ Override {settings}',
    description:
      'Right of a routing rule on the Workflow tab: for a matching document, the settings of the steps that have not run yet are changed. {settings} is the list of configuration keys it changes, such as extraction.model.',
  },
  overrideNoEffect: {
    id: 'configuration.workflow.overrideNoEffect',
    defaultMessage: '{table}, {row}: overriding {settings} changes nothing, because this profile does not use it.',
    description:
      'Note under the diagram on the Workflow tab. {table} is the name of a routing table; {row} is the name of its routing rule, or Default outcome; {settings} is the list of configuration keys it changes, such as classification.combined.llm.model.',
  },
  onByRule: {
    id: 'configuration.workflow.onByRule',
    defaultMessage: 'Only when a rule turns it on',
    description:
      'Under the Summarization step on the Workflow tab, in a profile that has summarization off: it runs only for a document whose routing rule overrides that setting.',
  },
  toOther: {
    id: 'configuration.workflow.toOther',
    defaultMessage: '→ {type}',
    description:
      'Right of a routing rule on the Workflow tab, for an action this screen has no name for. {type} is the action type as stored.',
  },
  reviewQueue: {
    id: 'configuration.workflow.reviewQueue',
    defaultMessage: 'Review queue',
    description: 'Under the id of a review queue on the Workflow tab.',
  },
  reviewer: {
    id: 'configuration.workflow.reviewer',
    defaultMessage: "Reviewer's decision",
    description: 'Node of the diagram on the Workflow tab where a reviewer completes, sends back or rejects a held document.',
  },
  edgeNoReview: {
    id: 'configuration.workflow.edgeNoReview',
    defaultMessage: 'No review',
    description:
      'Label of the arrow from the Review Routing step to the next step on the Workflow tab, taken by a document that is not held.',
  },
  edgeAllMet: {
    id: 'configuration.workflow.edgeAllMet',
    defaultMessage: 'met',
    description:
      'Label of the arrow from the Hold conditions row to the first routing rule on the Workflow tab, taken when the hold conditions are met.',
  },
  edgeNoMatch: {
    id: 'configuration.workflow.edgeNoMatch',
    defaultMessage: 'no match',
    description: 'Label of the arrow from a routing rule to the next one on the Workflow tab, taken when the rule does not match.',
  },
  edgeComplete: {
    id: 'configuration.workflow.edgeComplete',
    defaultMessage: 'Complete',
    description: "Label of the arrow from the reviewer's decision on the Workflow tab, taken when the reviewer completes the review.",
  },
  edgeReject: {
    id: 'configuration.workflow.edgeReject',
    defaultMessage: 'Reject',
    description: "Label of the arrow from the reviewer's decision to Rejected on the Workflow tab.",
  },
  edgeSendBack: {
    id: 'configuration.workflow.edgeSendBack',
    defaultMessage: 'Send back: processed again from classification',
    description: "Label of the arrow from the reviewer's decision back to the Classification step on the Workflow tab, in Pipeline mode.",
  },
  edgeSendBackBlueprint: {
    id: 'configuration.workflow.edgeSendBackBlueprint',
    defaultMessage: 'Send back: processed again from the beginning',
    description: "Label of the arrow from the reviewer's decision back to the first step on the Workflow tab, in Blueprint mode.",
  },
  edgeRunAgain: {
    id: 'configuration.workflow.edgeRunAgain',
    defaultMessage: 'Policy rules and routing run again',
    description: 'Label of the arrow from Apply Review Changes back up to policy rule validation on the Workflow tab.',
  },
  edgeProfile: {
    id: 'configuration.workflow.edgeProfile',
    defaultMessage: 'Profile {profile}',
    description:
      'Label of the arrow from a routing rule back to the step a document is processed again from, on the Workflow tab. {profile} is the configuration profile the run uses.',
  },
  edgeOverrides: {
    id: 'configuration.workflow.edgeOverrides',
    defaultMessage: 'Overrides: {keys}',
    description:
      'Label of the arrow from a routing rule back to the step a document is processed again from, on the Workflow tab. {keys} lists the settings the run changes, such as extraction.model.',
  },
  edgeProfileOverrides: {
    id: 'configuration.workflow.edgeProfileOverrides',
    defaultMessage: 'Profile {profile}, overrides: {keys}',
    description:
      'Label of the arrow from a routing rule back to the step a document is processed again from, on the Workflow tab. {profile} is the configuration profile the run uses; {keys} lists the settings it changes.',
  },
  unknownStage: {
    id: 'configuration.workflow.unknownStage',
    defaultMessage: 'Routing table {table} runs at {stage}, a point this view does not draw yet.',
    description: 'Note under the diagram on the Workflow tab. {table} is the id of a routing table; {stage} is its stage as stored.',
  },
  notInBlueprintMode: {
    id: 'configuration.workflow.notInBlueprintMode',
    defaultMessage: '{name} follows {step}, a step Blueprint mode does not have, so it does not run.',
    description:
      'Note under the diagram on the Workflow tab of a Blueprint mode profile. {name} is a hook or a routing table; {step} is the name of a Pipeline mode step.',
  },
});

/** The node ids of the steps, which are the step ids of idp_common.run_plan where there is one. */
const UPLOAD = 'upload';
const BLUEPRINT = 'blueprint';
const OCR = 'ocr';
const CLASSIFICATION = 'classification';
const EXTRACTION = 'extraction';
const ASSESSMENT = 'assessment';
const POLICY = 'policy_rule_validation';
const REVIEW_ROUTING = 'review_routing';
const SUMMARIZATION = 'summarization';
const EVALUATION = 'evaluation';
const COMPLETE = 'complete';
const REVIEWER = 'reviewer';
const APPLY = 'apply_review_changes';
const REJECTED = 'rejected';

/** The stage of the routing table the Review Routing step evaluates. */
export const REVIEW_ROUTING_STAGE = 'after_policy_rule_validation';

/** The stages among a step's hooks, each with the configuration section whose `postHook` list it runs among. */
const STAGE_SECTIONS: Readonly<Record<string, string>> = {
  post_ocr: 'ocr',
  post_classification: 'classification',
  post_rule_validation: 'rule_validation',
};

/**
 * The stage that runs once for the document after the sections are extracted and assessed,
 * before policy rule validation. It is not among the per-section `extraction.postHook`
 * hooks, and its tables run in table order: `order` is ignored there.
 */
const POST_EXTRACTION_STAGE = 'post_extraction';

/** The sections whose `postHook` hooks only Pipeline mode runs, with the step they follow. */
const PIPELINE_ONLY_SECTIONS: Readonly<Record<string, string>> = {
  ocr: OCR,
  classification: CLASSIFICATION,
  extraction: EXTRACTION,
};

/** The steps a `run_from` action can start at that Blueprint mode does in its one step. */
const BLUEPRINT_STEPS = new Set([CLASSIFICATION, EXTRACTION, ASSESSMENT]);

const ACTION_REVIEW_QUEUE = 'review_queue';
const ACTION_RUN_FROM = 'run_from';
const ACTION_OVERRIDE = 'override';
const HIT_POLICY_FIRST = 'FIRST';

type Rec = Record<string, unknown>;

const asRecord = (value: unknown): Rec => (value && typeof value === 'object' && !Array.isArray(value) ? (value as Rec) : {});
const asList = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
const asString = (value: unknown): string => (typeof value === 'string' ? value.trim() : '');
const at = (value: unknown, ...path: string[]): unknown => path.reduce<unknown>((current, key) => asRecord(current)[key], value);

const raw =
  (text: string): WorkflowText =>
  () =>
    text;
/** A message that takes no values. */
const say =
  (message: MessageDescriptor): WorkflowText =>
  (intl) =>
    intl.formatMessage(message);

/** A step's name, from the web UI's one set of step labels; the id when it has none. */
const stepName =
  (stepId: string): WorkflowText =>
  (intl) => {
    if (stepId === OCR) return intl.formatMessage(messages.ocr);
    const message = stepId ? stepMessage(stepId) : undefined;
    return message ? intl.formatMessage(message) : stepId || '—';
  };

/** A model id without its Region prefix and provider, which the box has no room for. */
export const shortModelId = (modelId: string): string => {
  const withoutRegion = modelId.replace(/^(us|eu|apac|ap|global|us-gov|ca|jp|au)\./, '');
  const dot = withoutRegion.indexOf('.');
  return dot > 0 && !withoutRegion.startsWith('arn:') ? withoutRegion.slice(dot + 1) : withoutRegion;
};

const modelLine = (modelId: unknown): WorkflowText[] => {
  const id = asString(modelId);
  return id ? [raw(shortModelId(id))] : [];
};

/** The order a hook or routing table has at its point; 100 when it has none, as the dispatcher reads it. */
const orderOf = (value: unknown): number => {
  const order = Number(value);
  return value === null || value === undefined || value === '' || !Number.isFinite(order) ? 100 : order;
};

/** A hook's name: the feature that registered it, else its Lambda function's name. */
const hookName = (hook: Rec): string => {
  const featureId = asString(hook.featureId);
  if (featureId) return featureId;
  const arn = asString(hook.arn);
  return arn.split(':').pop() || arn;
};

/** Whether the dispatcher invokes a hook: it is not switched off and names a Lambda function. */
const hookRuns = (hook: Rec): boolean => flagIsTrue(hook.enabled, true) && asString(hook.arn) !== '';

interface TableEntry {
  key: string;
  id: string;
  stage: string;
  enabled: boolean;
  table: Rec;
  index: number;
}

/** The key of the table drawn at the Review Routing step when the profile has none there. */
const BUILT_IN_TABLE_KEY = 'built-in';

/** `key`, or `key` with a number after it when a table of the profile has that key. */
const unusedKey = (tables: readonly TableEntry[], key: string): string => {
  const taken = new Set(tables.map((entry) => entry.key));
  let candidate = key;
  for (let number = 2; taken.has(candidate); number += 1) candidate = `${key}#${number}`;
  return candidate;
};

/** The routing tables of the profile, each with a key that is unique even when ids repeat. */
const readTables = (routing: unknown): TableEntry[] => {
  const seen = new Set<string>();
  return asList(asRecord(routing).tables).flatMap((value, index) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return [];
    const table = value as Rec;
    const id = asString(table.id) || `table-${index + 1}`;
    const key = seen.has(id) ? `${id}#${index}` : id;
    seen.add(key);
    return [{ key, id, stage: asString(table.stage) || REVIEW_ROUTING_STAGE, enabled: flagIsTrue(table.enabled, true), table, index }];
  });
};

interface ActionView {
  outcome: WorkflowText;
  queue?: string;
  runFrom?: { startAt: string; label?: WorkflowText };
  /** For an override: the settings it changes, by configuration key. */
  overrides?: Rec;
  /** The action turns summarization on in a run under this profile. */
  summarizes?: boolean;
}

const SUMMARIZATION_ENABLED = 'summarization.enabled';

const turnsSummarizationOn = (overrides: Rec): boolean => flagIsTrue(overrides[SUMMARIZATION_ENABLED], false);

/**
 * Whether the step reads the setting `key` in a run under this profile, as
 * `_idle_override_reason` in routing_validation.py answers for a save. `summarizes` is
 * whether summarization is on in a run that has the override.
 */
const overrideHasEffect = (config: Rec, key: string, summarizes: boolean): boolean => {
  if (key.startsWith('classification.combined.')) return asString(at(config, 'classification', 'strategy')) !== 'split_then_classify';
  if (key.startsWith('extraction.confidence.')) {
    return stepEnabled(config).assessment && asString(at(config, 'extraction', 'confidence', 'method')) !== 'decision_model';
  }
  if (key.startsWith('summarization.')) return summarizes || key === SUMMARIZATION_ENABLED;
  return true;
};

/** What the first action of an outcome does. An outcome holds at most one. */
const readAction = (actions: unknown, atReviewRouting: boolean): ActionView => {
  const action = asRecord(asList(actions).find((entry) => entry && typeof entry === 'object'));
  const type = asString(action.type);
  if (!type) return { outcome: say(atReviewRouting ? messages.toNoReview : messages.toContinue) };
  if (type === ACTION_REVIEW_QUEUE) {
    const queue = asString(action.queue);
    return queue ? { outcome: (intl) => intl.formatMessage(messages.toQueue, { queue }), queue } : { outcome: say(messages.toNoReview) };
  }
  if (type === ACTION_RUN_FROM) {
    const startAt = asString(action.start_at);
    const profile = asString(action.profile);
    const keys = Object.keys(asRecord(action.overrides)).join(', ');
    let label: WorkflowText | undefined;
    if (profile && keys) label = (intl) => intl.formatMessage(messages.edgeProfileOverrides, { profile, keys });
    else if (profile) label = (intl) => intl.formatMessage(messages.edgeProfile, { profile });
    else if (keys) label = (intl) => intl.formatMessage(messages.edgeOverrides, { keys });
    return {
      outcome: (intl) => intl.formatMessage(messages.toRunFrom, { step: stepName(startAt)(intl) }),
      runFrom: { startAt, label },
      summarizes: !profile && turnsSummarizationOn(asRecord(action.overrides)),
    };
  }
  if (type === ACTION_OVERRIDE) {
    const overrides = asRecord(action.overrides);
    return {
      outcome: (intl) => intl.formatMessage(messages.toOverride, { settings: Object.keys(overrides).join(', ') || '—' }),
      overrides,
      summarizes: !atReviewRouting && turnsSummarizationOn(overrides),
    };
  }
  return { outcome: (intl) => intl.formatMessage(messages.toOther, { type }) };
};

/** A rule's conditions in one line, as the Routing Rules tab words them. */
const conditionsLine =
  (conditions: unknown): WorkflowText =>
  (intl) => {
    const list = asList(conditions)
      .map(asRecord)
      .map(
        (condition): RoutingCondition => ({
          input: asString(condition.input),
          path: asString(condition.path),
          aggregate: asString(condition.aggregate),
          test: typeof condition.test === 'string' ? condition.test : String(condition.test ?? ''),
        }),
      );
    return list.length === 0
      ? intl.formatMessage(messages.everyDocument)
      : intl.formatList(
          list.map((condition) => conditionText(condition, intl)),
          { type: 'conjunction' },
        );
  };

class GraphBuilder {
  readonly nodes = new Map<string, WorkflowNode>();

  readonly edges: WorkflowEdge[] = [];

  /** The main line, with the nodes that are left out, so an edge to one of them can go to the next. */
  readonly line: { id: string; drawn: boolean }[] = [];

  readonly section: string[] = [];

  readonly columns: WorkflowColumn[] = [];

  readonly queues: string[] = [];

  readonly notDrawn: WorkflowText[] = [];

  /** Rows whose action runs the document again, resolved once the main line is known. */
  readonly reruns: { from: string; startAt: string; label?: WorkflowText; disabled: boolean }[] = [];

  /** Rows whose action overrides settings, resolved the same way. */
  readonly overrides: { from: string; name: WorkflowText; table: TableEntry; settings: Rec; disabled: boolean }[] = [];

  /** The rows that are on and turn summarization on for a document. */
  readonly summarizes = new Set<string>();

  constructor(private readonly showDisabled: boolean) {}

  /** Adds a node unless it is off and disabled items are not asked for. Returns whether it was added. */
  add(node: WorkflowNode): boolean {
    if (node.disabled && !this.showDisabled) return false;
    this.nodes.set(node.id, node.disabled ? { ...node, details: [say(messages.disabled)] } : node);
    return true;
  }

  /** Adds a node to the main line. */
  step(node: WorkflowNode, inSection = false): boolean {
    const drawn = this.add(node);
    this.line.push({ id: node.id, drawn });
    if (drawn && inSection) this.section.push(node.id);
    return drawn;
  }

  edge(edge: Omit<WorkflowEdge, 'id'>): void {
    this.edges.push({ ...edge, id: `${edge.kind}:${edge.from}->${edge.to}:${this.edges.length}` });
  }

  /** The node an edge to `id` reaches: `id` when it is drawn, else the next drawn node of the main line. */
  resolve(id: string): string | undefined {
    const index = this.line.findIndex((entry) => entry.id === id);
    if (index < 0) return undefined;
    return this.line.slice(index).find((entry) => entry.drawn)?.id;
  }

  /** The queue node for a queue id, added the first time a row sends a document to it. */
  queue(queueId: string, disabled: boolean): string {
    const id = `queue:${queueId}`;
    const existing = this.nodes.get(id);
    if (!existing) {
      this.nodes.set(id, { id, kind: 'queue', title: raw(queueId), details: [say(messages.reviewQueue)], disabled });
      this.queues.push(id);
    } else if (existing.disabled && !disabled) {
      // A queue is off only when every row that sends to it is.
      this.nodes.set(id, { ...existing, disabled: false });
    }
    return id;
  }
}

/** Adds a routing table's rows under its decision, with the edges from each row. */
const addTableRows = (
  builder: GraphBuilder,
  entry: TableEntry,
  decision: string,
  disabled: boolean,
  atReviewRouting: boolean,
  firstRows: WorkflowNode[],
): void => {
  const rows: string[] = [];
  firstRows.forEach((row) => {
    if (builder.add({ ...row, disabled: row.disabled || disabled })) rows.push(row.id);
  });
  const target = (ruleId?: string): WorkflowTarget => ({ kind: 'routing', tableId: entry.id, ruleId });
  const linkAction = (rowId: string, name: WorkflowText, action: ActionView, rowDisabled: boolean): void => {
    if (action.queue) {
      builder.edge({ from: rowId, to: builder.queue(action.queue, rowDisabled), kind: 'queue', disabled: rowDisabled });
    }
    if (action.runFrom) builder.reruns.push({ from: rowId, ...action.runFrom, disabled: rowDisabled });
    if (action.overrides) builder.overrides.push({ from: rowId, name, table: entry, settings: action.overrides, disabled: rowDisabled });
    if (action.summarizes && !rowDisabled) builder.summarizes.add(rowId);
  };

  asList(entry.table.rules).forEach((value, index) => {
    const rule = asRecord(value);
    const ruleId = asString(rule.id);
    const label = asString(rule.label) || ruleId || '—';
    const rowDisabled = disabled || !flagIsTrue(rule.enabled, true);
    const action = readAction(rule.actions, atReviewRouting);
    const id = `rule:${entry.key}:${index}`;
    const added = builder.add({
      id,
      kind: 'rule',
      title: (intl) => intl.formatMessage(messages.ruleTitle, { position: index + 1, label }),
      details: [conditionsLine(rule.conditions)],
      outcome: action.outcome,
      disabled: rowDisabled,
      target: target(ruleId || undefined),
    });
    if (!added) return;
    rows.push(id);
    linkAction(id, raw(label), action, rowDisabled);
  });

  const fallback = readAction(asRecord(entry.table.default_outcome).actions, atReviewRouting);
  const defaultId = `default:${entry.key}`;
  if (
    builder.add({
      id: defaultId,
      kind: 'rule',
      title: say(messages.defaultOutcome),
      details: [say(messages.defaultOutcomeDetail)],
      outcome: fallback.outcome,
      disabled,
      target: target(),
    })
  ) {
    rows.push(defaultId);
    linkAction(defaultId, say(messages.defaultOutcome), fallback, disabled);
  }

  builder.columns.push({ decision, rows });
  // The decision leads to its first row, and a row to the next. At the Review Routing step
  // the first row is the hold conditions, so "all met" leads to the first routing rule.
  const labelAfter = (row: number): WorkflowText | undefined => {
    if (row === 0) return say(atReviewRouting ? messages.edgeAllMet : messages.edgeNoMatch);
    if (row === 1 && atReviewRouting) return say(messages.edgeNoMatch);
    return undefined;
  };
  [decision, ...rows].forEach((from, index, chain) => {
    const to = chain[index + 1];
    if (!to) return;
    const label = index === 0 ? undefined : labelAfter(index - 1);
    builder.edge({ from, to, kind: 'table', label, disabled: Boolean(builder.nodes.get(to)?.disabled) });
  });
};

/** Adds a routing table that runs at a hook stage to the main line, as a decision with its rows under it. */
const addTableDecision = (builder: GraphBuilder, entry: TableEntry, inSection = false): void => {
  const decision = `table:${entry.key}`;
  const label = asString(entry.table.label) || entry.id;
  const hitPolicy = asString(entry.table.hit_policy) || HIT_POLICY_FIRST;
  const drawn = builder.step(
    {
      id: decision,
      kind: 'decision',
      title: raw(label),
      details: [hitPolicy === HIT_POLICY_FIRST ? say(messages.firstMatch) : raw(hitPolicy), say(messages.routingTable)],
      disabled: !entry.enabled,
      target: { kind: 'routing', tableId: entry.id },
    },
    inSection,
  );
  if (drawn) addTableRows(builder, entry, decision, !entry.enabled, false, []);
};

/** Adds the hooks and routing tables of a hook point to the main line, in the order they run. */
const addHookPoint = (builder: GraphBuilder, config: Rec, section: string, tables: TableEntry[], inSection = false): void => {
  type Item = { order: number; kind: 0 | 1; tie: string; add: () => void };
  const items: Item[] = [];

  asList(at(config, section, 'postHook')).forEach((value, index) => {
    const hook = asRecord(value);
    const name = hookName(hook);
    items.push({
      order: orderOf(hook.order),
      kind: 0,
      tie: asString(hook.featureId),
      add: () =>
        builder.step(
          {
            id: `hook:${section}:${index}`,
            kind: 'hook',
            title: say(messages.hook),
            details: [raw(name || '—')],
            disabled: !hookRuns(hook),
            target: { kind: 'settings', section },
          },
          inSection,
        ),
    });
  });

  tables.forEach((entry) => {
    items.push({
      order: orderOf(entry.table.order),
      kind: 1,
      tie: String(entry.index).padStart(4, '0'),
      add: () => addTableDecision(builder, entry, inSection),
    });
  });

  // The dispatcher runs a point's hooks by order, then feature id, compared by code point
  // as Python sorts. A routing table with the same order runs after the hooks.
  const byCodePoint = (x: string, y: string): number => {
    if (x < y) return -1;
    return x > y ? 1 : 0;
  };
  items
    .sort((a, b) => a.order - b.order || a.kind - b.kind || byCodePoint(a.tie, b.tie))
    .forEach((item) => {
      item.add();
    });
};

/** Adds the preprocessing or postprocessing hook, a single hook on its own section. */
const addFlatHook = (builder: GraphBuilder, config: Rec, section: 'preprocessing' | 'postprocessing'): void => {
  const hook = asRecord(config[section]);
  // A section with no Lambda function holds no hook: there is nothing to draw, on or off.
  if (!asString(hook.arn)) return;
  builder.step({
    id: `hook:${section}`,
    kind: 'hook',
    title: say(section === 'preprocessing' ? messages.preprocessingHook : messages.postprocessingHook),
    details: [raw(hookName(hook))],
    disabled: !hookRuns(hook),
    target: { kind: 'settings', section },
  });
};

const ocrDetails = (ocr: Rec): WorkflowText[] => {
  const backend = asString(ocr.backend).toLowerCase() || 'textract';
  if (backend === 'textract') {
    const features = asList(ocr.features)
      .map((feature) => asString(asRecord(feature).name) || asString(feature))
      .filter(Boolean);
    return [say(messages.ocrTextract), ...(features.length ? [raw(features.join(', '))] : [])];
  }
  if (backend === 'bedrock') return [say(messages.ocrBedrock), ...modelLine(ocr.model_id)];
  if (backend === 'bda') return [say(messages.ocrBda)];
  if (backend === 'textract-insights') return [say(messages.ocrTextractInsights)];
  if (backend === 'none') return [say(messages.ocrNone)];
  return [raw(backend)];
};

const classificationDetails = (classification: Rec): WorkflowText[] => {
  if (asString(classification.strategy) === 'split_then_classify') {
    return [
      ...modelLine(at(classification, 'split_then_classify', 'section_classification', 'llm', 'model')),
      say(messages.splitThenClassify),
    ];
  }
  const combined = asRecord(classification.combined);
  const model = at(combined, 'llm', 'model') ?? classification.model;
  return [...modelLine(model), say(asString(combined.granularity) === 'packet' ? messages.wholePacket : messages.pageByPage)];
};

const assessmentDetails = (config: Rec): WorkflowText[] => {
  const confidence = asRecord(at(config, 'extraction', 'confidence'));
  if (asString(confidence.mode) === 'integrated') return [say(messages.integratedConfidence)];
  return modelLine(confidence.model ?? at(config, 'assessment', 'model'));
};

/** The configuration's form values as the graph the Workflow tab draws. */
export const buildWorkflowGraph = (config: unknown, { showDisabled, builtInRules = [] }: WorkflowOptions): WorkflowGraph => {
  const cfg = asRecord(config);
  const enabled = stepEnabled(cfg);
  const blueprint = usesAwsBlueprints(cfg);
  const builder = new GraphBuilder(showDisabled);
  const settings = (section: string | null): WorkflowTarget => ({ kind: 'settings', section });

  const tables = readTables(cfg.routing);
  const tablesAt = (section: string): TableEntry[] => tables.filter((entry) => STAGE_SECTIONS[entry.stage] === section);
  const afterSections = tables.filter((entry) => entry.stage === POST_EXTRACTION_STAGE);
  tables
    .filter((entry) => entry.stage !== REVIEW_ROUTING_STAGE && entry.stage !== POST_EXTRACTION_STAGE && !STAGE_SECTIONS[entry.stage])
    .forEach((entry) =>
      builder.notDrawn.push((intl) => intl.formatMessage(messages.unknownStage, { table: entry.id, stage: entry.stage })),
    );

  builder.step({ id: UPLOAD, kind: 'terminal', title: say(messages.upload), details: [], disabled: false });
  addFlatHook(builder, cfg, 'preprocessing');

  if (blueprint) {
    const service = blueprintService(cfg);
    builder.step({
      id: BLUEPRINT,
      kind: 'step',
      title: (intl) => blueprintServiceName(service, intl),
      details: [say(messages.blueprintDetail)],
      disabled: false,
      wide: true,
      target: settings(null),
    });
    // What Pipeline mode runs after OCR, classification and extraction never runs here.
    Object.entries(PIPELINE_ONLY_SECTIONS).forEach(([section, step]) => {
      const names = [
        ...asList(at(cfg, section, 'postHook'))
          .map(asRecord)
          .filter(hookRuns)
          .map(hookName),
        ...[...tablesAt(section), ...(section === 'extraction' ? afterSections : [])]
          .filter((entry) => entry.enabled)
          .map((entry) => entry.id),
      ];
      names.forEach((name) =>
        builder.notDrawn.push((intl) => intl.formatMessage(messages.notInBlueprintMode, { name, step: stepName(step)(intl) })),
      );
    });
  } else {
    builder.step({
      id: OCR,
      kind: 'step',
      title: stepName(OCR),
      details: ocrDetails(asRecord(cfg.ocr)),
      disabled: false,
      target: settings('ocr'),
    });
    addHookPoint(builder, cfg, 'ocr', tablesAt('ocr'));
    builder.step({
      id: CLASSIFICATION,
      kind: 'step',
      title: stepName(CLASSIFICATION),
      details: classificationDetails(asRecord(cfg.classification)),
      disabled: false,
      target: settings('classification'),
    });
    addHookPoint(builder, cfg, 'classification', tablesAt('classification'));
    builder.step(
      {
        id: EXTRACTION,
        kind: 'step',
        title: stepName(EXTRACTION),
        details: modelLine(at(cfg, 'extraction', 'model')),
        disabled: false,
        target: settings('extraction'),
      },
      true,
    );
    addHookPoint(builder, cfg, 'extraction', [], true);
    builder.step(
      {
        id: ASSESSMENT,
        kind: 'step',
        title: stepName(ASSESSMENT),
        details: assessmentDetails(cfg),
        disabled: !enabled.assessment,
        target: settings('extraction'),
      },
      true,
    );
    // Once for the document, after its sections are extracted and assessed.
    afterSections.forEach((entry) => addTableDecision(builder, entry));
  }

  const policyCount = asList(cfg.policy_classes).length;
  builder.step({
    id: POLICY,
    kind: 'step',
    title: stepName(POLICY),
    details: [(intl) => intl.formatMessage(messages.policies, { count: policyCount })],
    disabled: !enabled.policy_rule_validation,
    target: settings('rule_validation'),
  });
  addHookPoint(builder, cfg, 'rule_validation', tablesAt('rule_validation'));

  // Review Routing evaluates the first enabled table at its stage, or the first table
  // there. With no table there, it runs the built-in routing rules (the server's default
  // table), drawn under a key no table of the profile has, so its rows are its own.
  const atRouting = tables.filter((entry) => entry.stage === REVIEW_ROUTING_STAGE);
  const routingEntry: TableEntry = atRouting.find((entry) => entry.enabled) ??
    atRouting[0] ?? {
      key: unusedKey(tables, BUILT_IN_TABLE_KEY),
      id: '',
      stage: REVIEW_ROUTING_STAGE,
      enabled: true,
      table: { rules: [...builtInRules] },
      index: -1,
    };
  const routingDisabled = !enabled.review_routing || !routingEntry.enabled;
  const placements = Number(at(cfg, 'routing', 'max_consecutive_placements'));
  const placementCount = Number.isInteger(placements) && placements >= 1 ? placements : 3;
  const routingDrawn = builder.step({
    id: REVIEW_ROUTING,
    kind: 'decision',
    title: stepName(REVIEW_ROUTING),
    details: [say(messages.firstMatch), (intl) => intl.formatMessage(messages.placements, { count: placementCount })],
    disabled: routingDisabled,
    target: { kind: 'routing', tableId: routingEntry.id },
  });
  if (routingDrawn) {
    addTableRows(builder, routingEntry, REVIEW_ROUTING, routingDisabled, true, [
      {
        id: `hold:${routingEntry.key}`,
        kind: 'rule',
        title: say(messages.holdTitle),
        details: [say(messages.holdDetail)],
        outcome: say(messages.holdOutcome),
        disabled: false,
        tall: true,
        target: settings('hitl'),
      },
    ]);
  }

  // A routing rule can turn summarization on for its documents in a profile that has it off.
  builder.step({
    id: SUMMARIZATION,
    kind: 'step',
    title: stepName(SUMMARIZATION),
    details: [...modelLine(at(cfg, 'summarization', 'model')), ...(enabled.summarization ? [] : [say(messages.onByRule)])],
    disabled: !enabled.summarization && builder.summarizes.size === 0,
    target: settings('summarization'),
  });
  addHookPoint(builder, cfg, 'summarization', []);
  builder.step({
    id: EVALUATION,
    kind: 'step',
    title: stepName(EVALUATION),
    details: modelLine(at(cfg, 'evaluation', 'llm_method', 'model')),
    disabled: !enabled.evaluation,
    target: settings('evaluation'),
  });
  addFlatHook(builder, cfg, 'postprocessing');
  builder.step({ id: COMPLETE, kind: 'terminal', title: say(messages.complete), details: [], disabled: false });

  const main = builder.line.filter((entry) => entry.drawn).map((entry) => entry.id);
  main.forEach((from, index) => {
    const to = main[index + 1];
    if (!to) return;
    builder.edge({ from, to, kind: 'flow', label: from === REVIEW_ROUTING ? say(messages.edgeNoReview) : undefined, disabled: false });
  });

  // A routing rule that runs the document again goes back to the step it starts at.
  builder.reruns.forEach((rerun) => {
    const start = blueprint && BLUEPRINT_STEPS.has(rerun.startAt) ? BLUEPRINT : rerun.startAt;
    const to = builder.resolve(start);
    if (to) builder.edge({ from: rerun.from, to, kind: 'rerun', label: rerun.label, disabled: rerun.disabled });
  });

  // A routing rule that overrides settings points at each step it changes. A step that is
  // not drawn, or that does not follow the rule's table, gets no edge: the save refuses an
  // override of a step that has run. An override the step does not read in this profile
  // gets none either, and is listed under the drawing.
  builder.overrides.forEach((override) => {
    const position = (id: string | undefined): number => builder.line.findIndex((entry) => entry.id === id);
    const column = builder.columns.find(({ rows }) => rows.includes(override.from));
    // The Review Routing step takes no override: a stored one is not followed.
    if (!column || column.decision === REVIEW_ROUTING) return;
    // Another table's override merges with this one, so it can turn summarization on for it.
    const summarizes =
      enabled.summarization ||
      builder.summarizes.has(override.from) ||
      builder.overrides.some((other) => !column.rows.includes(other.from) && builder.summarizes.has(other.from));
    const idle: string[] = [];
    const steps = new Map<string, boolean>();
    Object.keys(override.settings).forEach((key) => {
      const step = overrideKey(key)?.step;
      if (!step || position(step) < position(column.decision)) return;
      const works = overrideHasEffect(cfg, key, summarizes);
      if (!works) idle.push(key);
      steps.set(step, works || Boolean(steps.get(step)));
    });
    steps.forEach((works, step) => {
      if (!builder.nodes.has(step) || (!works && !showDisabled)) return;
      builder.edge({
        from: override.from,
        to: step,
        kind: 'override',
        disabled: override.disabled || !works || Boolean(builder.nodes.get(step)?.disabled),
      });
    });
    if (idle.length > 0 && !override.disabled) {
      builder.notDrawn.push((intl) =>
        intl.formatMessage(messages.overrideNoEffect, {
          table: asString(override.table.table.label) || override.table.id,
          row: override.name(intl),
          settings: idle.join(', '),
        }),
      );
    }
  });

  // A held document is reviewed. Complete applies the corrections and runs policy rule
  // validation and routing again; Send back processes it again from classification, which
  // is the beginning in Blueprint mode; Reject ends it.
  let review: WorkflowGraph['review'] = null;
  if (builder.queues.length > 0) {
    const reviewDisabled = builder.queues.every((id) => builder.nodes.get(id)?.disabled);
    builder.nodes.set(REVIEWER, { id: REVIEWER, kind: 'decision', title: say(messages.reviewer), details: [], disabled: reviewDisabled });
    builder.nodes.set(APPLY, { id: APPLY, kind: 'step', title: stepName(APPLY), details: [], disabled: reviewDisabled, wide: true });
    builder.nodes.set(REJECTED, { id: REJECTED, kind: 'terminal', title: say(messages.rejected), details: [], disabled: reviewDisabled });
    builder.queues.forEach((id) =>
      builder.edge({ from: id, to: REVIEWER, kind: 'review', disabled: Boolean(builder.nodes.get(id)?.disabled) }),
    );
    builder.edge({ from: REVIEWER, to: APPLY, kind: 'review', label: say(messages.edgeComplete), disabled: reviewDisabled });
    builder.edge({ from: REVIEWER, to: REJECTED, kind: 'review', label: say(messages.edgeReject), disabled: reviewDisabled });
    const again = builder.resolve(POLICY);
    if (again) builder.edge({ from: APPLY, to: again, kind: 'loop', label: say(messages.edgeRunAgain), disabled: reviewDisabled });
    builder.edge({
      from: REVIEWER,
      to: blueprint ? BLUEPRINT : CLASSIFICATION,
      kind: 'loop',
      label: say(blueprint ? messages.edgeSendBackBlueprint : messages.edgeSendBack),
      disabled: reviewDisabled,
    });
    review = { reviewer: REVIEWER, apply: APPLY, rejected: REJECTED };
  }

  return {
    mode: blueprint ? 'blueprint' : 'pipeline',
    nodes: [...builder.nodes.values()],
    edges: builder.edges,
    main,
    section: builder.section,
    columns: builder.columns,
    queues: builder.queues,
    review,
    notDrawn: builder.notDrawn,
  };
};
