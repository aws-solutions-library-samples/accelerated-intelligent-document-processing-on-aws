// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Config Pairing wizard — the primary UX for enabling PII redaction.
 *
 * An admin picks an EXISTING working configuration profile and a mode; the wizard
 * derives a matched PAIR by cloning that base:
 *   - initiating profile  (<base>__pii_stop | <base>__pii_go):
 *       a copy of the base + a `preprocessing` block (mode, model, redaction,
 *       companion pointer) and this feature's preprocessing.preHook entry.
 *   - companion profile   (<base>__pii_target):
 *       a copy of the base with its `preprocessing` section switched off — the
 *       redacted copy is processed under this profile.
 *
 * Both are written NON-ACTIVE via the host updateConfiguration mutation. The
 * admin then activates the initiating profile (optionally in one click here).
 *
 * This keeps the customer's real extraction settings authoritative and layers
 * redaction on top, instead of forking a whole config they must keep in sync.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Container,
  FormField,
  Header,
  Link,
  Multiselect,
  Select,
  Textarea,
  SpaceBetween,
  Spinner,
  StatusIndicator,
} from '@cloudscape-design/components';

import {
  activateVersion,
  getConfig,
  graphqlErrorMessage,
  listConfigVersions,
  saveConfigVersion,
  type ConfigVersion,
} from './hostGraphql';
import { companionConfig } from './companionConfig';
import {
  defineMessages,
  errorText,
  WordedError,
  type MessageDescriptor,
  type NoMessageValues,
  type TagFunction,
  type Text,
} from './i18n.generated';
import { customPatternProblems, customPatternWarnings, tokenizeProfile, type Worded } from './tokenizeConfig';
import { HOOK_ONLY_DOCS_URL, hookOnlyBaseWarning } from './hookOnly';

/**
 * The custom patterns example the help text shows: JSON the reader can copy into the field, so
 * it is the same in every language and is no part of the translated text.
 */
const customPatternsExample = '[{"name": "member_id", "pattern": "MB-\\d{6}", "entityType": "MEMBER_ID"}]';

const messages = defineMessages<{
  pairingInactiveHeader: NoMessageValues;
  pairingInactiveBody: NoMessageValues;
  pairingDescription: NoMessageValues;
  pairingRefreshAriaLabel: NoMessageValues;
  pairingTitle: NoMessageValues;
  pairingErrorHeader: NoMessageValues;
  pairingTokenizerArnMissing: NoMessageValues;
  pairingHookArnMissing: NoMessageValues;
  baseLabel: NoMessageValues;
  baseDescription: NoMessageValues;
  basePlaceholder: NoMessageValues;
  baseEmpty: NoMessageValues;
  baseActive: { readonly name: string };
  hookOnlyHeader: NoMessageValues;
  hookOnlyLink: NoMessageValues;
  modeLabel: NoMessageValues;
  modeStopLabel: NoMessageValues;
  modeStopDescription: NoMessageValues;
  modeContinueLabel: NoMessageValues;
  modeContinueDescription: NoMessageValues;
  modeTokenizeLabel: NoMessageValues;
  modeTokenizeDescription: NoMessageValues;
  methodsLabel: NoMessageValues;
  methodsDescription: NoMessageValues;
  methodsError: NoMessageValues;
  methodComprehend: NoMessageValues;
  methodRegex: NoMessageValues;
  methodLlm: NoMessageValues;
  llmModelLabel: NoMessageValues;
  llmModelDescription: NoMessageValues;
  imageModeLabel: NoMessageValues;
  imageModeTextOnly: NoMessageValues;
  imageModeMasked: NoMessageValues;
  customPatternsLabel: NoMessageValues;
  customPatternsDescription: { readonly example: string };
  detectionModelLabel: NoMessageValues;
  detectionModelDescription: NoMessageValues;
  modelHaiku: NoMessageValues;
  modelSonnet: NoMessageValues;
  modelNova: NoMessageValues;
  redactionLabel: NoMessageValues;
  redactionSynthetic: NoMessageValues;
  redactionBlackout: NoMessageValues;
  storeMappingLabel: NoMessageValues;
  storeMappingDescription: NoMessageValues;
  storeMappingCheckbox: NoMessageValues;
  willCreateTokenize: { readonly name: string; readonly b: TagFunction };
  willCreatePair: { readonly initiating: string; readonly companion: string; readonly b: TagFunction };
  saveTokenizeProfile: NoMessageValues;
  saveConfigPair: NoMessageValues;
  resultPairHeader: NoMessageValues;
  resultTokenizeHeader: NoMessageValues;
  resultInitiating: { readonly name: string; readonly b: TagFunction };
  resultProfile: { readonly name: string; readonly b: TagFunction };
  resultCompanion: { readonly name: string; readonly b: TagFunction };
  resultWarningsHeader: NoMessageValues;
  resultTokenizeNext: NoMessageValues;
  resultPairNext: NoMessageValues;
  activate: { readonly name: string };
}>({
  pairingInactiveHeader: {
    id: 'extensions.piiAnonymizer.pairing.inactiveHeader',
    defaultMessage: 'Subscription not active',
    description: "Heading of the notice shown in the Config Pairing tab of the PII Anonymization extension's page when the subscription is not active.",
  },
  pairingInactiveBody: {
    id: 'extensions.piiAnonymizer.pairing.inactiveBody',
    defaultMessage: 'Activate the subscription to configure PII redaction.',
    description: 'Text of the notice shown in the Config Pairing tab when the extension subscription is not active.',
  },
  pairingDescription: {
    id: 'extensions.piiAnonymizer.pairing.description',
    defaultMessage:
      'Create a matched pair of configuration profiles that redact PII before processing, cloned from one of your existing profiles.',
    description: 'Line under the title of the Config Pairing tab. A configuration profile is a named set of settings of the web UI.',
  },
  pairingRefreshAriaLabel: {
    id: 'extensions.piiAnonymizer.pairing.refreshAriaLabel',
    defaultMessage: 'Refresh configuration profiles',
    description: 'Accessibility label (not shown) of the icon button next to the title of the Config Pairing tab that reloads the list of configuration profiles.',
  },
  pairingTitle: {
    id: 'extensions.piiAnonymizer.pairing.title',
    defaultMessage: 'Config Pairing',
    description: 'Title of the Config Pairing tab, above its form.',
  },
  pairingErrorHeader: {
    id: 'extensions.piiAnonymizer.pairing.errorHeader',
    defaultMessage: 'Could not complete',
    description: 'Heading of the red error box of the Config Pairing tab; the error text is under it.',
  },
  pairingTokenizerArnMissing: {
    id: 'extensions.piiAnonymizer.pairing.tokenizerArnMissing',
    defaultMessage: 'The feature API did not report the tokenizer ARN. Update the extension to a version with tokenize-and-restore mode.',
    description:
      "Error in the Config Pairing tab when the extension's own API did not give the tokenizer's ARN (an AWS resource identifier). Tokenize and restore is the name of a mode of the form; use the same wording as the mode's label. A feature API is the extension's own API.",
  },
  pairingHookArnMissing: {
    id: 'extensions.piiAnonymizer.pairing.hookArnMissing',
    defaultMessage:
      'The feature API did not report the hook function ARN. Reload the page; if it persists, check the feature stack deployed cleanly.',
    description:
      "Error in the Config Pairing tab when the extension's own API did not give the ARN (an AWS resource identifier) of the extension's hook function. A feature API is the extension's own API; a feature stack is the extension's deployment.",
  },
  baseLabel: {
    id: 'extensions.piiAnonymizer.pairing.baseLabel',
    defaultMessage: 'Base configuration profile',
    description: 'Label of the drop-down in the Config Pairing form that picks the existing configuration profile the new profiles are copied from.',
  },
  baseDescription: {
    id: 'extensions.piiAnonymizer.pairing.baseDescription',
    defaultMessage: 'Your existing working config. The pair is cloned from this so your extraction settings are preserved.',
    description: 'Help text under the label of the base configuration profile drop-down. Config is short for configuration.',
  },
  basePlaceholder: {
    id: 'extensions.piiAnonymizer.pairing.basePlaceholder',
    defaultMessage: 'Choose a configuration profile to protect',
    description: 'Placeholder of the base configuration profile drop-down, shown before a profile is picked.',
  },
  baseEmpty: {
    id: 'extensions.piiAnonymizer.pairing.baseEmpty',
    defaultMessage: 'No eligible configuration profiles found',
    description: 'Text shown in the base configuration profile drop-down when no profile can be picked.',
  },
  baseActive: {
    id: 'extensions.piiAnonymizer.pairing.baseActive',
    defaultMessage: '{name} (active)',
    description:
      'Option of the base configuration profile drop-down for the profile that is currently active. {name} is the name of the profile, such as default; keep it as it is.',
  },
  hookOnlyHeader: {
    id: 'extensions.piiAnonymizer.pairing.hookOnlyHeader',
    defaultMessage: 'Hook-only base profile',
    description: "Heading of the warning box in the Config Pairing form shown when the chosen base profile is hook-only (every model call goes through a LambdaHook).",
  },
  hookOnlyLink: {
    id: 'extensions.piiAnonymizer.pairing.hookOnlyLink',
    defaultMessage: 'What a hook-only profile does not cover',
    description: 'Text of the link at the end of the hook-only warning that opens the documentation about hook-only profiles in a new tab.',
  },
  modeLabel: {
    id: 'extensions.piiAnonymizer.pairing.modeLabel',
    defaultMessage: 'Mode',
    description: 'Label of the drop-down in the Config Pairing form that picks how PII is protected.',
  },
  modeStopLabel: {
    id: 'extensions.piiAnonymizer.mode.stopLabel',
    defaultMessage: 'Redact copy and stop',
    description:
      'Option of the Mode drop-down: write a de-identified copy of the document and stop processing the original. The option is named in the hook-only warning (the message with the same wording in quotes); keep the two the same.',
  },
  modeStopDescription: {
    id: 'extensions.piiAnonymizer.mode.stopDescription',
    defaultMessage:
      'Write the de-identified copy, then DELETE the original entirely so only the redacted version remains — the processing pipeline sees no PII (the detection pass itself does see the original).',
    description:
      'Description under the option Redact copy and stop of the Mode drop-down. PII means personally identifiable information. DELETE is in capital letters for emphasis.',
  },
  modeContinueLabel: {
    id: 'extensions.piiAnonymizer.mode.continueLabel',
    defaultMessage: 'Redact copy and continue',
    description:
      'Option of the Mode drop-down: write a de-identified copy of the document and also keep processing the original. The option is named in the hook-only warning (the message with the same wording in quotes); keep the two the same.',
  },
  modeContinueDescription: {
    id: 'extensions.piiAnonymizer.mode.continueDescription',
    defaultMessage:
      'Write the de-identified copy AND keep processing the original as a separate document. Scope each to different users via allowedConfigVersions RBAC.',
    description:
      'Description under the option Redact copy and continue of the Mode drop-down. AND is in capital letters for emphasis. Keep allowedConfigVersions as written (a setting name); RBAC means role-based access control.',
  },
  modeTokenizeLabel: {
    id: 'extensions.piiAnonymizer.mode.tokenizeLabel',
    defaultMessage: 'Tokenize and restore',
    description:
      'Option of the Mode drop-down: replace PII with tokens during processing and restore the real values in the results. Also named in the notice that says a profile needs a model.',
  },
  modeTokenizeDescription: {
    id: 'extensions.piiAnonymizer.mode.tokenizeDescription',
    defaultMessage:
      'Replace PII in the OCR output with tokens (Comprehend and regex; no LLM unless selected), process only the tokens, and write restored extraction results. One profile, Pipeline mode with Textract OCR. Reviewers in the PiiRevealer group can show real values.',
    description:
      "Description under the option Tokenize and restore of the Mode drop-down. Keep Comprehend, Textract and PiiRevealer (a user group name) as written. Pipeline mode is a mode of the web UI; use the name the web UI shows for it. OCR means optical character recognition; LLM means large language model.",
  },
  methodsLabel: {
    id: 'extensions.piiAnonymizer.pairing.methodsLabel',
    defaultMessage: 'Detection methods',
    description: 'Label of the multi-select in the Config Pairing form (tokenize mode) that picks how PII is found.',
  },
  methodsDescription: {
    id: 'extensions.piiAnonymizer.pairing.methodsDescription',
    defaultMessage: 'Results of the selected methods are merged. Leave LLM off when no PII may reach a model.',
    description: 'Help text under the Detection methods multi-select. LLM means large language model, and names an option of the list.',
  },
  methodsError: {
    id: 'extensions.piiAnonymizer.pairing.methodsError',
    defaultMessage: 'Select at least one method.',
    description: 'Error under the Detection methods multi-select when no method is selected.',
  },
  methodComprehend: {
    id: 'extensions.piiAnonymizer.method.comprehend',
    defaultMessage: 'Amazon Comprehend',
    description: 'Option of the Detection methods multi-select. Amazon Comprehend is an AWS service name; keep it as written.',
  },
  methodRegex: {
    id: 'extensions.piiAnonymizer.method.regex',
    defaultMessage: 'Regex patterns (built-in and custom)',
    description: 'Option of the Detection methods multi-select: find PII with regular expressions. The option is named Regex patterns in the help text of the custom patterns field.',
  },
  methodLlm: {
    id: 'extensions.piiAnonymizer.method.llm',
    defaultMessage: 'LLM (text only; sends page text to the model)',
    description: 'Option of the Detection methods multi-select: find PII with a large language model (LLM).',
  },
  llmModelLabel: {
    id: 'extensions.piiAnonymizer.pairing.llmModelLabel',
    defaultMessage: 'LLM detection model',
    description: 'Label of the drop-down in the Config Pairing form (tokenize mode) that picks the model the LLM detection method uses.',
  },
  llmModelDescription: {
    id: 'extensions.piiAnonymizer.pairing.llmModelDescription',
    defaultMessage: "The model the LLM method sends each page's text to. Claude Haiku is the default.",
    description: 'Help text under the LLM detection model drop-down. Claude Haiku is a model name; keep it as written.',
  },
  imageModeLabel: {
    id: 'extensions.piiAnonymizer.pairing.imageModeLabel',
    defaultMessage: 'Page images models receive',
    description: 'Label of the drop-down in the Config Pairing form (tokenize mode) that picks what page images the processing models get.',
  },
  imageModeTextOnly: {
    id: 'extensions.piiAnonymizer.imageMode.textOnly',
    defaultMessage: 'Text only (no page pixels reach any model; reviewers see the page with tokens drawn in)',
    description: 'Option of the Page images models receive drop-down.',
  },
  imageModeMasked: {
    id: 'extensions.piiAnonymizer.imageMode.masked',
    defaultMessage: 'Tokenized images to models too (tokens drawn over PII, signatures and figures blacked out; anything missed is visible)',
    description: 'Option of the Page images models receive drop-down.',
  },
  customPatternsLabel: {
    id: 'extensions.piiAnonymizer.pairing.customPatternsLabel',
    defaultMessage: 'Custom regex patterns (optional)',
    description: 'Label of the text area in the Config Pairing form (tokenize mode) where regular expression patterns can be typed as JSON.',
  },
  customPatternsDescription: {
    id: 'extensions.piiAnonymizer.pairing.customPatternsDescription',
    defaultMessage:
      'JSON list, for example {example}. A group named value limits the token to that group. Checked again, with timing probes, when a document is processed. Used only when Regex patterns is selected.',
    description:
      'Help text under the Custom regex patterns text area. {example} is a JSON example of one custom pattern, code the reader can copy, the same in every language. The word value in "A group named value" is a group name in the pattern: keep it. Regex patterns is the label of an option of the Detection methods list; use the same wording.',
  },
  detectionModelLabel: {
    id: 'extensions.piiAnonymizer.pairing.detectionModelLabel',
    defaultMessage: 'PII detection model',
    description: 'Label of the drop-down in the Config Pairing form (redaction modes) that picks the model that finds PII.',
  },
  detectionModelDescription: {
    id: 'extensions.piiAnonymizer.pairing.detectionModelDescription',
    defaultMessage: 'Runs a detection pass per page before processing. Claude Haiku is the default (large output budget for dense forms).',
    description: 'Help text under the PII detection model drop-down. Claude Haiku is a model name; keep it as written.',
  },
  modelHaiku: {
    id: 'extensions.piiAnonymizer.model.haiku',
    defaultMessage: 'Claude Haiku 4.5 (recommended — large output, strong recall)',
    description: 'Option of the detection model drop-downs. Keep the model name Claude Haiku 4.5 as written.',
  },
  modelSonnet: {
    id: 'extensions.piiAnonymizer.model.sonnet',
    defaultMessage: 'Claude Sonnet 5 (best quality, highest cost)',
    description: 'Option of the detection model drop-downs. Keep the model name Claude Sonnet 5 as written.',
  },
  modelNova: {
    id: 'extensions.piiAnonymizer.model.nova',
    defaultMessage: 'Amazon Nova Lite (cheapest — may truncate on dense docs)',
    description: 'Option of the detection model drop-downs. Keep the model name Amazon Nova Lite as written.',
  },
  redactionLabel: {
    id: 'extensions.piiAnonymizer.pairing.redactionLabel',
    defaultMessage: 'Redaction style',
    description: 'Label of the drop-down in the Config Pairing form (redaction modes) that picks how PII is replaced.',
  },
  redactionSynthetic: {
    id: 'extensions.piiAnonymizer.redaction.synthetic',
    defaultMessage: 'Synthetic (structure-preserving fake values — keeps extraction accuracy)',
    description: 'Option of the Redaction style drop-down: replace PII with fake values of the same shape.',
  },
  redactionBlackout: {
    id: 'extensions.piiAnonymizer.redaction.blackout',
    defaultMessage: 'Blackout (solid boxes / [REDACTED])',
    description: 'Option of the Redaction style drop-down: cover PII with solid boxes or the text [REDACTED]. Keep [REDACTED] as written: it is the text the redacted documents contain.',
  },
  storeMappingLabel: {
    id: 'extensions.piiAnonymizer.pairing.storeMappingLabel',
    defaultMessage: 'Store PII mapping (sensitive)',
    description: 'Label of the check box field in the Config Pairing form (redaction modes) that decides whether the real-to-fake value map is saved.',
  },
  storeMappingDescription: {
    id: 'extensions.piiAnonymizer.pairing.storeMappingDescription',
    defaultMessage:
      "When synthetic redaction is used, save the original→fake value map so it can be viewed in the Redaction Report. The mapping IS real PII (a re-identification key); it is encrypted and shown only to users with access to the original's configuration profile. Off by default.",
    description:
      'Help text under the Store PII mapping label. Redaction Report is the name of the other tab of the page; use the wording of that tab. IS is in capital letters for emphasis.',
  },
  storeMappingCheckbox: {
    id: 'extensions.piiAnonymizer.pairing.storeMappingCheckbox',
    defaultMessage: 'Store original→synthetic mapping for this pair',
    description: 'Text of the check box of the Store PII mapping field.',
  },
  willCreateTokenize: {
    id: 'extensions.piiAnonymizer.pairing.willCreateTokenize',
    defaultMessage: 'Will create <b>{name}</b>, non-active. Documents uploaded under it are tokenized after OCR and processed as tokens.',
    description:
      'Note under the form in tokenize mode, before saving. {name} is the name of the configuration profile that will be created, such as my-base__pii_tokens; keep it as it is. The <b> tag makes the name bold. OCR means optical character recognition.',
  },
  willCreatePair: {
    id: 'extensions.piiAnonymizer.pairing.willCreatePair',
    defaultMessage:
      'Will create <b>{initiating}</b> (initiating, with redaction) and <b>{companion}</b> (companion, processes the redacted copy). Both start non-active.',
    description:
      'Note under the form in the redaction modes, before saving. {initiating} and {companion} are names of the two configuration profiles that will be created, such as my-base__pii_stop and my-base__pii_target; keep them as they are. The <b> tags make the names bold.',
  },
  saveTokenizeProfile: {
    id: 'extensions.piiAnonymizer.pairing.saveTokenizeProfile',
    defaultMessage: 'Save tokenize profile',
    description: 'Button of the Config Pairing form in tokenize mode that saves the new configuration profile.',
  },
  saveConfigPair: {
    id: 'extensions.piiAnonymizer.pairing.saveConfigPair',
    defaultMessage: 'Save config pair',
    description: 'Button of the Config Pairing form in the redaction modes that saves the pair of new configuration profiles.',
  },
  resultPairHeader: {
    id: 'extensions.piiAnonymizer.result.pairHeader',
    defaultMessage: 'Config pair created (non-active)',
    description: 'Heading of the green box shown after the pair of profiles was saved. Non-active means the profiles are saved but not in use.',
  },
  resultTokenizeHeader: {
    id: 'extensions.piiAnonymizer.result.tokenizeHeader',
    defaultMessage: 'Tokenize profile created (non-active)',
    description: 'Heading of the green box shown after the tokenize profile was saved. Non-active means the profile is saved but not in use.',
  },
  resultInitiating: {
    id: 'extensions.piiAnonymizer.result.initiating',
    defaultMessage: 'Initiating: <b>{name}</b>',
    description:
      'Line of the green result box naming the initiating profile of a pair, the one that redacts before processing. {name} is the profile name, such as my-base__pii_stop; keep it as it is. The <b> tag makes the name bold.',
  },
  resultProfile: {
    id: 'extensions.piiAnonymizer.result.profile',
    defaultMessage: 'Profile: <b>{name}</b>',
    description:
      'Line of the green result box naming the saved tokenize profile. {name} is the profile name, such as my-base__pii_tokens; keep it as it is. The <b> tag makes the name bold.',
  },
  resultCompanion: {
    id: 'extensions.piiAnonymizer.result.companion',
    defaultMessage: 'Companion: <b>{name}</b>',
    description:
      'Line of the green result box naming the companion profile of a pair, the one that processes the redacted copy. {name} is the profile name, such as my-base__pii_target; keep it as it is. The <b> tag makes the name bold.',
  },
  resultWarningsHeader: {
    id: 'extensions.piiAnonymizer.result.warningsHeader',
    defaultMessage: 'Saved, with warnings',
    description: 'Heading of the yellow box inside the green result box that lists what to know about the saved profile.',
  },
  resultTokenizeNext: {
    id: 'extensions.piiAnonymizer.result.tokenizeNext',
    defaultMessage:
      "Activate the profile to start tokenizing. Restored extraction results are written to the extension's restricted bucket; reviewers in the PiiRevealer group can show real values in the section editor.",
    description:
      'Next-step text in the green result box after saving a tokenize profile. Keep PiiRevealer (a user group name) as written. The section editor is a screen of the web UI; use the name the web UI shows for it.',
  },
  resultPairNext: {
    id: 'extensions.piiAnonymizer.result.pairNext',
    defaultMessage:
      'Activate the initiating profile to start redacting. Documents uploaded under it are redacted first; the redacted copy is processed under the companion profile. A document that upload metadata, a prefix mapping or an attribute mapping routes to another profile is not redacted.',
    description: 'Next-step text in the green result box after saving a pair of profiles.',
  },
  activate: {
    id: 'extensions.piiAnonymizer.result.activate',
    defaultMessage: 'Activate {name}',
    description: 'Button of the green result box that makes the saved profile the active one. {name} is the profile name, such as my-base__pii_stop; keep it as it is.',
  },
});

const HOOK_FEATURE_ID = 'pii-anonymizer';

const bold: TagFunction = (chunks, key) => <b key={key}>{chunks}</b>;

/** An option as the module holds it: its value and the messages its label and description come from. */
interface OptionSpec {
  value: string;
  label: MessageDescriptor<NoMessageValues>;
  description?: MessageDescriptor<NoMessageValues>;
}

const MODE_OPTIONS: OptionSpec[] = [
  { value: 'redactcopy_and_stop', label: messages.modeStopLabel, description: messages.modeStopDescription },
  { value: 'redactcopy_and_continue', label: messages.modeContinueLabel, description: messages.modeContinueDescription },
  { value: 'tokenize_and_restore', label: messages.modeTokenizeLabel, description: messages.modeTokenizeDescription },
];

const METHOD_OPTIONS: OptionSpec[] = [
  { value: 'comprehend', label: messages.methodComprehend },
  { value: 'regex', label: messages.methodRegex },
  { value: 'llm', label: messages.methodLlm },
];

const IMAGE_MODE_OPTIONS: OptionSpec[] = [
  { value: 'text_only', label: messages.imageModeTextOnly },
  { value: 'masked', label: messages.imageModeMasked },
];

// The shipped options are US inference profiles, which an EU Region rejects.
// Region-name prefix -> {US id: the id callable from that Region}, a copy of
// `_REGIONAL_MODEL_IDS` in ../../ui-deployer/handler.py, held equal to it (and it
// to the host's deploy-time swap) by ui-deployer/tests/test_regional_models.py.
const REGIONAL_MODEL_IDS: Record<string, Record<string, string>> = {
  'eu-': {
    'us.anthropic.claude-haiku-4-5-20251001-v1:0': 'eu.anthropic.claude-haiku-4-5-20251001-v1:0',
    'us.anthropic.claude-sonnet-5': 'eu.anthropic.claude-sonnet-5',
    'us.amazon.nova-lite-v1:0': 'eu.amazon.nova-lite-v1:0',
  },
  'ca-': {
    'us.amazon.nova-lite-v1:0': 'ca.amazon.nova-lite-v1:0',
  },
};

function regionalModelId(modelId: string, region: string | null | undefined): string {
  if (!region) return modelId;
  for (const [prefix, row] of Object.entries(REGIONAL_MODEL_IDS)) {
    if (region.startsWith(prefix)) {
      return Object.prototype.hasOwnProperty.call(row, modelId) ? row[modelId] : modelId;
    }
  }
  return modelId;
}

const MODEL_OPTIONS: OptionSpec[] = [
  { value: 'us.anthropic.claude-haiku-4-5-20251001-v1:0', label: messages.modelHaiku },
  { value: 'us.anthropic.claude-sonnet-5', label: messages.modelSonnet },
  { value: 'us.amazon.nova-lite-v1:0', label: messages.modelNova },
];

const REDACTION_OPTIONS: OptionSpec[] = [
  { value: 'synthetic', label: messages.redactionSynthetic },
  { value: 'blackout', label: messages.redactionBlackout },
];

interface Opt {
  value: string;
  label: string;
  description?: string;
}

/** The options worded in the UI's language. */
const wordOptions = (text: Text, specs: OptionSpec[]): Opt[] =>
  specs.map((o) => ({
    value: o.value,
    label: text.t(o.label),
    ...(o.description ? { description: text.t(o.description) } : {}),
  }));

/** A warning of the result box: a message of this page (key and values) or a server's text as sent. */
type ResultWarning = Worded | string;

const warningId = (w: ResultWarning): string => (typeof w === 'string' ? `s:${w}` : `k:${w.message.id}:${JSON.stringify(w.values ?? {})}`);

function uniqueWarnings(list: ResultWarning[]): ResultWarning[] {
  const seen = new Set<string>();
  return list.filter((w) => {
    const id = warningId(w);
    if (seen.has(id)) return false;
    seen.add(id);
    return true;
  });
}

/** A message of this page with its values, in the UI's language (the helpers' descriptors carry their own argument types). */
const word = (text: Text, w: Worded): string =>
  (text.t as unknown as (message: Worded['message'], values: NonNullable<Worded['values']>) => string)(w.message, w.values ?? {});

const wordWarning = (text: Text, w: ResultWarning): string => (typeof w === 'string' ? w : word(text, w));

/** What an error shows: this page's own text in the UI's language, a server's text as it was sent. */
function shownError(text: Text, e: unknown): string {
  if (e instanceof WordedError) return errorText(text, e);
  return graphqlErrorMessage(e);
}

const ConfigPairingView: React.FC<{
  text: Text;
  enabled: boolean;
  hookFunctionArn: string | null;
  region?: string | null;
  tokenizerFunctionArn?: string | null;
}> = ({ text, enabled, hookFunctionArn, region, tokenizerFunctionArn }) => {
  const modeOptions = wordOptions(text, MODE_OPTIONS);
  const methodOptions = wordOptions(text, METHOD_OPTIONS);
  const imageModeOptions = wordOptions(text, IMAGE_MODE_OPTIONS);
  const modelOptions = wordOptions(text, MODEL_OPTIONS);
  const redactionOptions = wordOptions(text, REDACTION_OPTIONS);

  const [versions, setVersions] = useState<ConfigVersion[]>([]);
  const [loading, setLoading] = useState(false);
  // Each choice keeps its VALUE; the option shown is found in the options built for this render.
  const [baseValue, setBaseValue] = useState<string | null>(null);
  const [modeValue, setModeValue] = useState(MODE_OPTIONS[0].value);
  // The model's US id; the one saved is the id callable from the stack's Region, which
  // arrives after the first render.
  const [modelId, setModelId] = useState(MODEL_OPTIONS[0].value);
  const [redactionValue, setRedactionValue] = useState(REDACTION_OPTIONS[0].value);
  const [storeMapping, setStoreMapping] = useState(false);
  const [methodValues, setMethodValues] = useState<string[]>(METHOD_OPTIONS.slice(0, 2).map((o) => o.value));
  const [imageModeValue, setImageModeValue] = useState(IMAGE_MODE_OPTIONS[0].value);
  const [customPatterns, setCustomPatterns] = useState('');
  const base = baseValue === null ? null : { value: baseValue };
  const mode = { value: modeValue };
  const model = { value: regionalModelId(modelId, region) };
  const redaction = { value: redactionValue };
  const methods = methodValues.map((value) => ({ value }));
  const tokenize = mode.value === 'tokenize_and_restore';
  const regexSelected = methods.some((m) => m.value === 'regex');
  const patternProblems = tokenize && regexSelected ? customPatternProblems(customPatterns) : [];
  const patternWarnings = tokenize && regexSelected ? customPatternWarnings(customPatterns) : [];
  const llmSelected = methods.some((m) => m.value === 'llm');
  const hookOnlyWarning = hookOnlyBaseWarning(
    base ? versions.find((v) => v.versionName === base.value) : null,
    { tokenize, methods: methods.map((m) => m.value) },
  );
  const [busy, setBusy] = useState(false);
  // The error itself, worded where it is shown: a switch of language rewords it.
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<{
    initiating: string;
    companion: string;
    warnings: ResultWarning[];
  } | null>(null);

  const refresh = React.useCallback(() => {
    if (!enabled) return;
    setLoading(true);
    setError(null);
    listConfigVersions()
      .then((v) => setVersions(v))
      .catch((e) => setError(e))
      .finally(() => setLoading(false));
  }, [enabled]);

  useEffect(refresh, [refresh]);

  // Short, intuitive suffixes (profile names are capped at 50 chars):
  //   __pii_stop    initiating, redactcopy_and_stop
  //   __pii_go      initiating, redactcopy_and_continue
  //   __pii_target  companion (processes the redacted copy)
  const suffix = tokenize ? '__pii_tokens' : mode.value === 'redactcopy_and_stop' ? '__pii_stop' : '__pii_go';
  // Truncate the base so the full name (with the longest suffix) stays <= 50.
  const maxBase = 50 - '__pii_target'.length;
  const baseTrunc = base ? base.value.slice(0, maxBase) : '';
  const initiatingName = base ? `${baseTrunc}${suffix}` : '';
  const companionName = base ? `${baseTrunc}__pii_target` : '';

  async function createTokenizeProfile() {
    if (!base) return;
    if (!tokenizerFunctionArn) {
      setError(new WordedError(messages.pairingTokenizerArnMissing));
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const baseConfig = await getConfig(base.value);
      const built = tokenizeProfile(baseConfig, tokenizerFunctionArn, {
        methods: methods.map((m) => m.value),
        imageMode: imageModeValue as 'text_only' | 'masked',
        customPatterns,
        llmModelId: model.value,
      });
      // The description is stored configuration: English, whatever the UI's language.
      const saveWarnings = await saveConfigVersion(
        initiatingName,
        built.config,
        `PII tokenize-and-restore of ${base.value} — tokens after OCR, restored results at the end.`,
        base.value,
      );
      setResult({
        initiating: initiatingName,
        companion: '',
        warnings: uniqueWarnings([...(hookOnlyWarning ? [hookOnlyWarning] : []), ...built.warnings, ...saveWarnings]),
      });
      refresh();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  async function createPair() {
    if (!base) return;
    if (tokenize) return createTokenizeProfile();
    if (!hookFunctionArn) {
      setError(new WordedError(messages.pairingHookArnMissing));
      return;
    }
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      // Fetch the base config once; both derived versions start from it.
      const baseConfig = await getConfig(base.value);

      const companion = companionConfig(baseConfig);
      // The descriptions are stored configuration: English, whatever the UI's language.
      const companionWarnings = await saveConfigVersion(
        companionName,
        companion,
        `PII companion of ${base.value} — processes the redacted copy (preprocessing off).`,
        base.value,
      );

      // Initiating: base + a GENERIC preprocessing hook (single, flat: arn/args
      // live directly on the preprocessing section). The hook reads all its PII
      // settings from `args` (keeping the step reusable for any job). onError=fail
      // for stop mode (fail closed — never leak PII), else continue. The hook ARN
      // comes from the feature API's /config (GET).
      const args = [
        { key: 'mode', value: mode.value },
        { key: 'companion_config_version', value: companionName },
        { key: 'model_id', value: model.value },
        {
          key: 'model_provider',
          value: model.value.includes('nova') ? 'amazon' : 'anthropic',
        },
        { key: 'redaction_mode', value: redaction.value },
        { key: 'store_mapping', value: storeMapping ? 'true' : 'false' },
      ];
      const initiating = {
        ...baseConfig,
        preprocessing: {
          enabled: true,
          featureId: HOOK_FEATURE_ID,
          arn: hookFunctionArn,
          onError: mode.value === 'redactcopy_and_stop' ? 'fail' : 'continue',
          args,
        },
      };
      // The mode's label in English, as the description has always said it.
      const modeLabelEnglish = (MODE_OPTIONS.find((o) => o.value === mode.value)?.label ?? MODE_OPTIONS[0].label).defaultMessage;
      const initiatingWarnings = await saveConfigVersion(
        initiatingName,
        initiating,
        `PII ${modeLabelEnglish} of ${base.value} — redacts before processing.`,
        base.value,
      );

      setResult({
        initiating: initiatingName,
        companion: companionName,
        // Both profiles are cloned from one base, so a warning about the base's
        // settings comes back from both saves; show it once.
        warnings: uniqueWarnings([...(hookOnlyWarning ? [hookOnlyWarning] : []), ...companionWarnings, ...initiatingWarnings]),
      });
      refresh();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  async function activate() {
    if (!result) return;
    setBusy(true);
    setError(null);
    try {
      await activateVersion(result.initiating);
      refresh();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  if (!enabled) {
    return (
      <Alert type="info" header={text.t(messages.pairingInactiveHeader)}>
        {text.t(messages.pairingInactiveBody)}
      </Alert>
    );
  }

  const versionOptions: Opt[] = versions
    // Don't offer feature-derived versions as a base (avoid nesting).
    .filter((v) => !/__pii_(stop|go|target|tokens)$/.test(v.versionName))
    .map((v) => ({
      value: v.versionName,
      label: v.isActive ? text.t(messages.baseActive, { name: v.versionName }) : v.versionName,
      description: v.description,
    }));

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={text.t(messages.pairingDescription)}
          actions={
            <Button
              iconName="refresh"
              onClick={refresh}
              disabled={busy}
              ariaLabel={text.t(messages.pairingRefreshAriaLabel)}
            />
          }
        >
          {text.t(messages.pairingTitle)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error !== null && (
          <Alert type="error" header={text.t(messages.pairingErrorHeader)} dismissible onDismiss={() => setError(null)}>
            {shownError(text, error)}
          </Alert>
        )}

        {loading ? (
          <Spinner />
        ) : (
          <SpaceBetween size="l">
            <FormField label={text.t(messages.baseLabel)} description={text.t(messages.baseDescription)}>
              <Select
                selectedOption={versionOptions.find((o) => o.value === baseValue) ?? null}
                onChange={({ detail }) => setBaseValue(detail.selectedOption.value ?? null)}
                options={versionOptions}
                placeholder={text.t(messages.basePlaceholder)}
                empty={text.t(messages.baseEmpty)}
              />
            </FormField>
            {hookOnlyWarning && (
              <Alert type="warning" header={text.t(messages.hookOnlyHeader)}>
                {text.t(hookOnlyWarning.message)}{' '}
                <Link external href={HOOK_ONLY_DOCS_URL}>
                  {text.t(messages.hookOnlyLink)}
                </Link>
              </Alert>
            )}

            <FormField label={text.t(messages.modeLabel)}>
              <Select
                selectedOption={modeOptions.find((o) => o.value === modeValue) ?? modeOptions[0]}
                onChange={({ detail }) => setModeValue(detail.selectedOption.value ?? MODE_OPTIONS[0].value)}
                options={modeOptions}
              />
            </FormField>

            {tokenize && (
              <>
                <FormField
                  label={text.t(messages.methodsLabel)}
                  description={text.t(messages.methodsDescription)}
                  errorText={methods.length === 0 ? text.t(messages.methodsError) : undefined}
                >
                  <Multiselect
                    selectedOptions={methodValues.flatMap((v) => methodOptions.filter((o) => o.value === v))}
                    onChange={({ detail }) => setMethodValues(detail.selectedOptions.flatMap((o) => (o.value ? [o.value] : [])))}
                    options={methodOptions}
                  />
                </FormField>
                {llmSelected && (
                  <FormField label={text.t(messages.llmModelLabel)} description={text.t(messages.llmModelDescription)}>
                    <Select
                      selectedOption={modelOptions.find((o) => o.value === modelId) ?? modelOptions[0]}
                      onChange={({ detail }) => setModelId(detail.selectedOption.value ?? MODEL_OPTIONS[0].value)}
                      options={modelOptions}
                    />
                  </FormField>
                )}
                {/* Stretched: the chosen option's label is a sentence (« Texte seulement (aucun pixel de
                    page ne parvient à un modèle; … ») of 755 px, wider than a form field's 681. */}
                <FormField label={text.t(messages.imageModeLabel)} stretch>
                  <Select
                    selectedOption={imageModeOptions.find((o) => o.value === imageModeValue) ?? imageModeOptions[0]}
                    onChange={({ detail }) => setImageModeValue(detail.selectedOption.value ?? IMAGE_MODE_OPTIONS[0].value)}
                    options={imageModeOptions}
                  />
                </FormField>
                <FormField
                  label={text.t(messages.customPatternsLabel)}
                  description={text.t(messages.customPatternsDescription, { example: customPatternsExample })}
                  errorText={
                    patternProblems.length > 0
                      ? patternProblems.map((p) => word(text, p)).join(' ')
                      : undefined
                  }
                  warningText={
                    patternWarnings.length > 0
                      ? patternWarnings.map((p) => word(text, p)).join(' ')
                      : undefined
                  }
                >
                  <Textarea value={customPatterns} disabled={!regexSelected} onChange={({ detail }) => setCustomPatterns(detail.value)} rows={4} />
                </FormField>
              </>
            )}

            {!tokenize && (
            <FormField
              label={text.t(messages.detectionModelLabel)}
              description={text.t(messages.detectionModelDescription)}
            >
              <Select
                selectedOption={modelOptions.find((o) => o.value === modelId) ?? modelOptions[0]}
                onChange={({ detail }) => setModelId(detail.selectedOption.value ?? MODEL_OPTIONS[0].value)}
                options={modelOptions}
              />
            </FormField>

            )}

            {!tokenize && (
            <>
            <FormField label={text.t(messages.redactionLabel)}>
              <Select
                selectedOption={redactionOptions.find((o) => o.value === redactionValue) ?? redactionOptions[0]}
                onChange={({ detail }) => setRedactionValue(detail.selectedOption.value ?? REDACTION_OPTIONS[0].value)}
                options={redactionOptions}
              />
            </FormField>

            <FormField
              label={text.t(messages.storeMappingLabel)}
              description={text.t(messages.storeMappingDescription)}
            >
              <Checkbox
                checked={storeMapping}
                onChange={({ detail }) => setStoreMapping(detail.checked)}
                disabled={redaction.value !== 'synthetic'}
              >
                {text.t(messages.storeMappingCheckbox)}
              </Checkbox>
            </FormField>
            </>
            )}

            {base && tokenize && (
              <Box variant="p" color="text-body-secondary">
                {React.Children.toArray(text.rich(messages.willCreateTokenize, { name: initiatingName, b: bold }))}
              </Box>
            )}
            {base && !tokenize && (
              <Box variant="p" color="text-body-secondary">
                {React.Children.toArray(
                  text.rich(messages.willCreatePair, { initiating: initiatingName, companion: companionName, b: bold }),
                )}
              </Box>
            )}

            <SpaceBetween size="xs" direction="horizontal">
              <Button
                variant="primary"
                onClick={createPair}
                loading={busy}
                disabled={!base || (tokenize && (methods.length === 0 || patternProblems.length > 0))}
              >
                {/* "Save", not "Create": the story harness's commit guard refuses a Create
                    only inside a dialog, and this form is a page. The English of both labels
                    starts with a verb the guard refuses (test_wizard_commit_labels.py). */}
                {text.t(tokenize ? messages.saveTokenizeProfile : messages.saveConfigPair)}
              </Button>
            </SpaceBetween>

            {result && (
              <Alert
                type="success"
                header={text.t(result.companion ? messages.resultPairHeader : messages.resultTokenizeHeader)}
              >
                <SpaceBetween size="s">
                  <div>
                    <StatusIndicator type="success" />{' '}
                    {React.Children.toArray(
                      text.rich(result.companion ? messages.resultInitiating : messages.resultProfile, { name: result.initiating, b: bold }),
                    )}
                    {result.companion && (
                      <>
                        <br />
                        <StatusIndicator type="success" />{' '}
                        {React.Children.toArray(text.rich(messages.resultCompanion, { name: result.companion, b: bold }))}
                      </>
                    )}
                  </div>
                  {result.warnings.length > 0 && (
                    <Alert type="warning" header={text.t(messages.resultWarningsHeader)}>
                      <ul>
                        {result.warnings.map((w) => (
                          <li key={warningId(w)}>{wordWarning(text, w)}</li>
                        ))}
                      </ul>
                    </Alert>
                  )}
                  {!result.companion && <Box>{text.t(messages.resultTokenizeNext)}</Box>}
                  {result.companion && <Box>{text.t(messages.resultPairNext)}</Box>}
                  <Button onClick={activate} loading={busy}>
                    {text.t(messages.activate, { name: result.initiating })}
                  </Button>
                </SpaceBetween>
              </Alert>
            )}
          </SpaceBetween>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default ConfigPairingView;
