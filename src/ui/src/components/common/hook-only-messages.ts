// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What the web UI says about a hook-only configuration profile (one whose
// `model_routing.require_lambda_hook` is on, so every model call goes through a
// LambdaHook). Which features, settings and options these apply to comes from
// constants/hook-only-policy.json (utils/hook-only-policy.ts); the English `reason`
// strings in that file are inventory data, and these messages are what a user reads.
// A feature or option key the file gains before a message is written here falls back
// to the generic message, so the UI never offers a refused feature for want of text.
import { defineMessages, type IntlShape, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import type { HookOnlyFeature } from '../../utils/hook-only-policy';

/** Why a feature is not offered while the active configuration profile is hook-only, by feature key. */
export const hookOnlyFeatureMessages = defineMessages<Record<HookOnlyFeature | 'generic', NoMessageValues>>({
  quick_start: {
    id: 'hookOnly.feature.quickStart',
    defaultMessage:
      'Quick Start is turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and Quick Start has no hook path.',
    description:
      'Why Quick Start is not offered. A hook-only configuration profile sends every model call to a custom Lambda function (the LambdaHook); keep LambdaHook as it is.',
  },
  agent_companion_chat: {
    id: 'hookOnly.feature.agentCompanionChat',
    defaultMessage:
      'The agent chat is turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and the agents have no hook path.',
    description:
      'Shown on the Agent Companion Chat and Agent Analysis pages in place of the question box, and as the reason a setting of the agent chat is disabled. Keep LambdaHook as it is.',
  },
  error_analyzer: {
    id: 'hookOnly.feature.errorAnalyzer',
    defaultMessage:
      'Troubleshoot is turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and the error analyzer has no hook path.',
    description:
      'Reason on the disabled Troubleshoot button of a document, which runs the error analyzer agent, and on its model setting. Keep LambdaHook as it is.',
  },
  multi_document_discovery: {
    id: 'hookOnly.feature.multiDocumentDiscovery',
    defaultMessage:
      'Multi-document discovery is turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and multi-document discovery has no hook path.',
    description:
      'Shown on the Multiple Documents tab of the Discovery page in place of the upload form, and as the reason its model settings are disabled. Keep LambdaHook as it is.',
  },
  knowledge_base_query: {
    id: 'hookOnly.feature.knowledgeBaseQuery',
    defaultMessage:
      'Knowledge base queries are turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and the knowledge base has no hook path.',
    description: 'Shown on the Knowledge Base page in place of the question box. Keep LambdaHook as it is.',
  },
  workflow_agent_steps: {
    id: 'hookOnly.feature.workflowAgentSteps',
    defaultMessage:
      'Workflow agent steps are turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and an agent step has no hook path.',
    description: 'Why the agent steps of a workflow do not run. Keep LambdaHook as it is.',
  },
  generic: {
    id: 'hookOnly.feature.generic',
    defaultMessage:
      'This feature is turned off because the active configuration profile is hook-only: every model call must go through a LambdaHook, and this feature has no hook path.',
    description: 'Why a feature is not offered, for a feature with no message of its own. Keep LambdaHook as it is.',
  },
});

/** Why a setting is disabled in a hook-only profile: its feature does not run while one is active. */
export const hookOnlySettingMessages = defineMessages<
  Record<'agent_companion_chat' | 'error_analyzer' | 'multi_document_discovery' | 'generic', NoMessageValues>
>({
  agent_companion_chat: {
    id: 'hookOnly.setting.agentCompanionChat',
    defaultMessage: 'Not used in a hook-only profile: the agent chat is turned off while a hook-only profile is active.',
    description:
      'Under a disabled model setting of the agent chat on the Configuration page, when the profile being edited is hook-only (every model call goes through a LambdaHook).',
  },
  error_analyzer: {
    id: 'hookOnly.setting.errorAnalyzer',
    defaultMessage: 'Not used in a hook-only profile: Troubleshoot (the error analyzer) is turned off while a hook-only profile is active.',
    description:
      'Under the disabled model setting of the error analyzer agent on the Configuration page, when the profile being edited is hook-only. Troubleshoot is the name of the button on a document.',
  },
  multi_document_discovery: {
    id: 'hookOnly.setting.multiDocumentDiscovery',
    defaultMessage: 'Not used in a hook-only profile: multi-document discovery is turned off while a hook-only profile is active.',
    description:
      'Under a disabled model setting of multi-document discovery on the Configuration page, when the profile being edited is hook-only.',
  },
  generic: {
    id: 'hookOnly.setting.generic',
    defaultMessage:
      'Not used in a hook-only profile: the feature this setting belongs to is turned off while a hook-only profile is active.',
    description:
      'Under a disabled setting on the Configuration page, when the profile being edited is hook-only, for a feature with no message of its own.',
  },
});

/** The model settings of a hook-only profile, which offer only LambdaHook. */
export const hookOnlyFieldMessages = defineMessages<{
  lambdaHookOnly: NoMessageValues;
  lambdaHookOrEmpty: NoMessageValues;
  enterLambdaHook: NoMessageValues;
  valueNotAllowed: { readonly value: string };
  schemaOverride: NoMessageValues;
}>({
  lambdaHookOnly: {
    id: 'hookOnly.field.lambdaHookOnly',
    defaultMessage: 'Hook-only profile: LambdaHook is the only model offered. Set its hook ARN below.',
    description:
      'Under a model setting on the Configuration page when the profile is hook-only, so the picker offers only LambdaHook (a custom Lambda function). Keep LambdaHook and ARN as they are.',
  },
  lambdaHookOrEmpty: {
    id: 'hookOnly.field.lambdaHookOrEmpty',
    defaultMessage: 'Hook-only profile: choose LambdaHook, or leave it empty so that no other model is named.',
    description:
      'Under an escalation model setting on the Configuration page when the profile is hook-only: the picker offers LambdaHook (a custom Lambda function) and an empty choice. Keep LambdaHook as it is.',
  },
  enterLambdaHook: {
    id: 'hookOnly.field.enterLambdaHook',
    defaultMessage: 'Hook-only profile: enter LambdaHook and set its hook ARN.',
    description:
      'Under a free-text model setting (the embeddings model) on the Configuration page when the profile is hook-only. Keep LambdaHook and ARN as they are.',
  },
  valueNotAllowed: {
    id: 'hookOnly.field.valueNotAllowed',
    defaultMessage: '{value} is not allowed in a hook-only profile, and a save is refused: choose LambdaHook.',
    description:
      'Warning under a model setting on the Configuration page when the profile is hook-only and the setting still names another model. {value} is that model id, as stored. Keep LambdaHook as it is.',
  },
  schemaOverride: {
    id: 'hookOnly.field.schemaOverride',
    defaultMessage: 'Hook-only profile: an override can only be LambdaHook, or empty to use the global setting.',
    description:
      'Under the model override pickers of a document class in the schema editor, when the profile is hook-only (every model call goes through a LambdaHook). Keep LambdaHook as it is.',
  },
});

/** Why an option is not offered in a hook-only profile, by option key. */
export const hookOnlyOptionMessages = defineMessages<Record<'blueprint_mode' | 'bda_ocr_backend' | 'generic', NoMessageValues>>({
  blueprint_mode: {
    id: 'hookOnly.option.blueprintMode',
    defaultMessage:
      'Blueprint mode cannot be on in a hook-only profile: the managed service calls its own models, which cannot go through a LambdaHook.',
    description: 'Under the Blueprint mode toggle on the Configuration page, when the profile is hook-only. Keep LambdaHook as it is.',
  },
  bda_ocr_backend: {
    id: 'hookOnly.option.bdaOcrBackend',
    defaultMessage:
      'Bedrock Data Automation is not offered in a hook-only profile: it runs its own models on the document, which cannot go through a LambdaHook.',
    description:
      'Under the OCR backend picker on the Configuration page, when the profile is hook-only, so the Bedrock Data Automation choice is not offered. Keep the product name and LambdaHook as they are.',
  },
  generic: {
    id: 'hookOnly.option.generic',
    defaultMessage: 'Some choices are not offered in a hook-only profile, because their model calls cannot go through a LambdaHook.',
    description:
      'Under a setting on the Configuration page when the profile is hook-only, for an option with no message of its own. Keep LambdaHook as it is.',
  },
});

const pick = <K extends string>(
  table: Record<K, TypedMessageDescriptor<NoMessageValues>>,
  key: string,
  fallback: K,
): TypedMessageDescriptor<NoMessageValues> => (Object.prototype.hasOwnProperty.call(table, key) ? table[key as K] : table[fallback]);

/** The message for a refused feature's key. */
export const hookOnlyFeatureMessage = (feature: string): TypedMessageDescriptor<NoMessageValues> =>
  pick(hookOnlyFeatureMessages, feature, 'generic');

/** The message for a disabled setting of a refused feature. */
export const hookOnlySettingMessage = (feature: string): TypedMessageDescriptor<NoMessageValues> =>
  pick(hookOnlySettingMessages, feature, 'generic');

/** The message for a rejected option's key. */
export const hookOnlyOptionMessage = (option: string): TypedMessageDescriptor<NoMessageValues> =>
  pick(hookOnlyOptionMessages, option, 'generic');

/** A refused feature's reason, in the UI's language. */
export const hookOnlyFeatureReason = (feature: string, intl: IntlShape): string => intl.formatMessage(hookOnlyFeatureMessage(feature));
