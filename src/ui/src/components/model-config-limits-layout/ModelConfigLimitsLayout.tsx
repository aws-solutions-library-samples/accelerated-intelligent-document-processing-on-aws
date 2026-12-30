// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useEffect } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  Alert,
  Spinner,
  Form,
  Table,
  Input,
  Modal,
  FormField,
  RadioGroup,
  Autosuggest,
  ExpandableSection,
  StatusIndicator,
} from '@cloudscape-design/components';
import Editor from '@monaco-editor/react';

import yaml from 'js-yaml';
import useModelConfigLimits from '../../hooks/use-model-config-limits';
import usePricing from '../../hooks/use-pricing';
import { getErrorMessage } from '../../utils/errorUtils';
import { getJsonValidationError } from '../common/utilities';
import useUserRole from '../../hooks/use-user-role';
import { PricingData } from '../../graphql/awsjson-types';
import ViewModeDropdown, { type ViewMode } from '../common/ViewModeDropdown';

/** The views this page offers in its view switch; the first is the default. */
const VIEW_MODES: readonly ViewMode[] = ['table', 'json', 'yaml'];

interface ModelLimitEntry {
  pattern: string;
  max_output_tokens: number | string;
  max_input_tokens?: number | string | null;
  description?: string | null;
  reference?: string | null;
}

interface ModelConfigLimitsFormValues {
  model_limits: ModelLimitEntry[];
}

const messages = defineMessages<{
  title: NoMessageValues;
  loading: NoMessageValues;
  loadErrorHeader: NoMessageValues;
  retry: NoMessageValues;
  unavailableHeader: NoMessageValues;
  unavailableBody: NoMessageValues;
  addModalHeader: NoMessageValues;
  cancel: NoMessageValues;
  add: NoMessageValues;
  patternLabel: NoMessageValues;
  patternDescription: NoMessageValues;
  maxOutputLabel: NoMessageValues;
  maxOutputDescription: NoMessageValues;
  maxInputLabel: NoMessageValues;
  maxInputDescription: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
  restoreModalHeader: NoMessageValues;
  restoreConfirm: NoMessageValues;
  restoreBody: NoMessageValues;
  exportModalHeader: NoMessageValues;
  exportConfirm: NoMessageValues;
  fileFormat: NoMessageValues;
  fileName: NoMessageValues;
  pageDescription: { readonly strong: MessageTag };
  export: NoMessageValues;
  import: NoMessageValues;
  addPattern: NoMessageValues;
  restoreAll: NoMessageValues;
  save: NoMessageValues;
  headingAdmin: NoMessageValues;
  headingViewer: NoMessageValues;
  syncingHeader: NoMessageValues;
  syncingBody: NoMessageValues;
  savedHeader: NoMessageValues;
  savedBody: NoMessageValues;
  saveErrorHeader: NoMessageValues;
  importErrorHeader: NoMessageValues;
  validationHeader: NoMessageValues;
  testHeader: NoMessageValues;
  testDescription: NoMessageValues;
  testModelIdLabel: NoMessageValues;
  testModelIdDescription: NoMessageValues;
  testEnteredText: { readonly value: string };
  testEmpty: NoMessageValues;
  testAriaLabel: NoMessageValues;
  matchedHeader: { readonly entry: number };
  matchedPattern: { readonly code: MessageTag; readonly pattern: string };
  matchedMaxOutput: { readonly strong: MessageTag; readonly value: string };
  matchedMaxInput: { readonly strong: MessageTag; readonly value: string };
  noMatchHeader: NoMessageValues;
  noMatchBody: NoMessageValues;
  skippedInvalid: { readonly count: number; readonly rows: string };
  noLimitsHeader: NoMessageValues;
  noLimitsBody: NoMessageValues;
  colPattern: NoMessageValues;
  colMaxOutput: NoMessageValues;
  colMaxInput: NoMessageValues;
  colDescription: NoMessageValues;
  colActions: NoMessageValues;
  ariaPattern: NoMessageValues;
  ariaMaxOutput: NoMessageValues;
  ariaMaxInput: NoMessageValues;
  ariaDescription: NoMessageValues;
  moveUp: NoMessageValues;
  moveDown: NoMessageValues;
  deleteEntry: NoMessageValues;
  yamlConvertFailed: NoMessageValues;
  invalidJson: { readonly error: string };
  invalidYaml: { readonly error: string };
  cannotSaveNoList: NoMessageValues;
  cannotSaveEmptyPattern: { readonly entry: number };
  cannotSaveMaxOutput: { readonly entry: number; readonly pattern: string };
  cannotSaveMaxInput: { readonly entry: number; readonly pattern: string };
  cannotSaveValidation: NoMessageValues;
  saveFailed: NoMessageValues;
  restoreFailed: NoMessageValues;
  errorDetail: { readonly error: string };
  exportFailed: { readonly error: string };
  invalidFileFormat: NoMessageValues;
  importFailed: { readonly error: string };
}>({
  title: {
    id: 'modelConfigLimits.layout.title',
    defaultMessage: 'Model Limits',
    description: 'Heading of the Model Limits page while it loads, or when it failed to load.',
  },
  loading: {
    id: 'modelConfigLimits.layout.loading',
    defaultMessage: 'Loading model limits...',
    description: 'Text under the spinner on the Model Limits page while the limits load.',
  },
  loadErrorHeader: {
    id: 'modelConfigLimits.layout.loadErrorHeader',
    defaultMessage: 'Error loading model limits',
    description: 'Header of the error alert on the Model Limits page when the limits could not be loaded. The reason follows it.',
  },
  retry: {
    id: 'modelConfigLimits.layout.retry',
    defaultMessage: 'Retry',
    description: 'Button in the error alerts of the Model Limits page that loads the limits again. Short.',
  },
  unavailableHeader: {
    id: 'modelConfigLimits.layout.unavailableHeader',
    defaultMessage: 'Model limits not available',
    description: 'Header of the error alert on the Model Limits page when the server returned no limits.',
  },
  unavailableBody: {
    id: 'modelConfigLimits.layout.unavailableBody',
    defaultMessage: 'Unable to load model limits data.',
    description: 'Text of the error alert on the Model Limits page when the server returned no limits.',
  },
  addModalHeader: {
    id: 'modelConfigLimits.layout.addModalHeader',
    defaultMessage: 'Add Model Pattern',
    description: 'Title of the dialog on the Model Limits page that adds a new limit entry.',
  },
  cancel: {
    id: 'modelConfigLimits.layout.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes a dialog on the Model Limits page (add, restore, export) without acting. Short.',
  },
  add: {
    id: 'modelConfigLimits.layout.add',
    defaultMessage: 'Add',
    description: 'Button of the Add Model Pattern dialog that adds the entry to the list. Short.',
  },
  patternLabel: {
    id: 'modelConfigLimits.layout.patternLabel',
    defaultMessage: 'Model ID pattern (regex)',
    description: 'Field label in the Add Model Pattern dialog. The field holds a regular expression matched against Bedrock model IDs.',
  },
  patternDescription: {
    id: 'modelConfigLimits.layout.patternDescription',
    defaultMessage:
      "Case-insensitive regular expression matched against the Bedrock model ID (e.g., 'claude-sonnet-4-5', 'nova-pro'). The new entry is added at the top of the list — the first matching pattern wins.",
    description:
      'Help text under the pattern field in the Add Model Pattern dialog. The model IDs in quotes are examples and stay as they are.',
  },
  maxOutputLabel: {
    id: 'modelConfigLimits.layout.maxOutputLabel',
    defaultMessage: 'Max output tokens',
    description: 'Field label in the Add Model Pattern dialog for the largest number of output tokens the model can produce.',
  },
  maxOutputDescription: {
    id: 'modelConfigLimits.layout.maxOutputDescription',
    defaultMessage: 'Maximum output tokens the model supports',
    description: 'Help text under the Max output tokens field in the Add Model Pattern dialog.',
  },
  maxInputLabel: {
    id: 'modelConfigLimits.layout.maxInputLabel',
    defaultMessage: 'Max input tokens (optional)',
    description: 'Field label in the Add Model Pattern dialog for the size of the model input context window. The field may be left empty.',
  },
  maxInputDescription: {
    id: 'modelConfigLimits.layout.maxInputDescription',
    defaultMessage: 'Maximum input context window, for reference',
    description: 'Help text under the Max input tokens field in the Add Model Pattern dialog.',
  },
  descriptionLabel: {
    id: 'modelConfigLimits.layout.descriptionLabel',
    defaultMessage: 'Description (optional)',
    description: 'Field label in the Add Model Pattern dialog for a free-text description of the entry. The field may be left empty.',
  },
  descriptionPlaceholder: {
    id: 'modelConfigLimits.layout.descriptionPlaceholder',
    defaultMessage: 'Claude Sonnet 4.5',
    description:
      'Example shown in the empty Description field of the Add Model Pattern dialog: the name of the model the pattern matches. A product name: keep it as it is.',
  },
  restoreModalHeader: {
    id: 'modelConfigLimits.layout.restoreModalHeader',
    defaultMessage: 'Restore Model Limits to Default',
    description: 'Title of the confirmation dialog that restores every model limit to its default.',
  },
  restoreConfirm: {
    id: 'modelConfigLimits.layout.restoreConfirm',
    defaultMessage: 'Restore Defaults',
    description: 'Confirm button of the restore-to-default dialog on the Model Limits page. Short.',
  },
  restoreBody: {
    id: 'modelConfigLimits.layout.restoreBody',
    defaultMessage:
      'Are you sure you want to restore all model limits to their default settings? This will discard all custom model limit changes.',
    description: 'Question in the restore-to-default dialog on the Model Limits page.',
  },
  exportModalHeader: {
    id: 'modelConfigLimits.layout.exportModalHeader',
    defaultMessage: 'Export Model Limits',
    description: 'Title of the dialog on the Model Limits page that downloads the limits as a file.',
  },
  exportConfirm: {
    id: 'modelConfigLimits.layout.exportConfirm',
    defaultMessage: 'Export',
    description: 'Button of the Export Model Limits dialog that downloads the file. Short.',
  },
  fileFormat: {
    id: 'modelConfigLimits.layout.fileFormat',
    defaultMessage: 'File format',
    description: 'Field label in the Export Model Limits dialog for the choice between YAML and JSON.',
  },
  fileName: {
    id: 'modelConfigLimits.layout.fileName',
    defaultMessage: 'File name',
    description: 'Field label in the Export Model Limits dialog for the name of the downloaded file, without its extension.',
  },
  pageDescription: {
    id: 'modelConfigLimits.layout.pageDescription',
    defaultMessage:
      'Configure per-model token limits used when invoking Bedrock models. Entries are matched against the model ID <strong>in order — the first matching pattern wins</strong>, so keep more specific patterns above broader ones. Changes apply to running workers within about a minute.',
    description:
      'Explanation under the heading of the Model Limits page. The text between <strong> tags is shown in bold: keep the tags around the rule that the first matching pattern wins.',
  },
  export: {
    id: 'modelConfigLimits.layout.export',
    defaultMessage: 'Export',
    description: 'Button above the Model Limits list that opens the export dialog. Short.',
  },
  import: {
    id: 'modelConfigLimits.layout.import',
    defaultMessage: 'Import',
    description: 'Button above the Model Limits list (administrators) that loads the limits from a YAML or JSON file. Short.',
  },
  addPattern: {
    id: 'modelConfigLimits.layout.addPattern',
    defaultMessage: 'Add Pattern',
    description: 'Button above the Model Limits list (administrators) that opens the dialog to add a limit entry. Short.',
  },
  restoreAll: {
    id: 'modelConfigLimits.layout.restoreAll',
    defaultMessage: 'Restore default (All)',
    description: 'Button above the Model Limits list (administrators) that restores every limit to its default. Short.',
  },
  save: {
    id: 'modelConfigLimits.layout.save',
    defaultMessage: 'Save changes',
    description: 'Button above the Model Limits list (administrators) that saves the limits. Short.',
  },
  headingAdmin: {
    id: 'modelConfigLimits.layout.headingAdmin',
    defaultMessage: 'Model Limits Configuration',
    description: 'Heading of the Model Limits page for an administrator, who can edit.',
  },
  headingViewer: {
    id: 'modelConfigLimits.layout.headingViewer',
    defaultMessage: 'View Model Limits',
    description: 'Heading of the Model Limits page for a user who can only read.',
  },
  syncingHeader: {
    id: 'modelConfigLimits.layout.syncingHeader',
    defaultMessage: 'Syncing model limits...',
    description: 'Header of the information alert shown while the Model Limits page reloads in the background.',
  },
  syncingBody: {
    id: 'modelConfigLimits.layout.syncingBody',
    defaultMessage: 'Refreshing data from server',
    description: 'Text next to the spinner in the information alert shown while the Model Limits page reloads.',
  },
  savedHeader: {
    id: 'modelConfigLimits.layout.savedHeader',
    defaultMessage: 'Model limits saved successfully',
    description: 'Header of the success alert shown after the model limits are saved or restored.',
  },
  savedBody: {
    id: 'modelConfigLimits.layout.savedBody',
    defaultMessage: 'Your model limit changes have been saved. Running workers pick up the change within about a minute.',
    description: 'Text of the success alert shown after the model limits are saved or restored.',
  },
  saveErrorHeader: {
    id: 'modelConfigLimits.layout.saveErrorHeader',
    defaultMessage: 'Error saving model limits',
    description: 'Header of the error alert on the Model Limits page when saving, restoring or exporting failed. The reason follows it.',
  },
  importErrorHeader: {
    id: 'modelConfigLimits.layout.importErrorHeader',
    defaultMessage: 'Import error',
    description: 'Header of the error alert on the Model Limits page when importing a file failed. The reason follows it.',
  },
  validationHeader: {
    id: 'modelConfigLimits.layout.validationHeader',
    defaultMessage: 'Validation errors',
    description: 'Header of the warning alert on the Model Limits page that lists why the JSON or YAML text cannot be read.',
  },
  testHeader: {
    id: 'modelConfigLimits.layout.testHeader',
    defaultMessage: 'Test a model ID',
    description: 'Header of the collapsible section on the Model Limits page that finds which limit entry applies to a model ID.',
  },
  testDescription: {
    id: 'modelConfigLimits.layout.testDescription',
    defaultMessage:
      'Check which limit entry a Bedrock model ID resolves to, using the same first-match logic as the runtime. Reflects the current (unsaved) list.',
    description: 'Description under the header of the Test a model ID section.',
  },
  testModelIdLabel: {
    id: 'modelConfigLimits.layout.testModelIdLabel',
    defaultMessage: 'Model ID',
    description: 'Field label in the Test a model ID section.',
  },
  testModelIdDescription: {
    id: 'modelConfigLimits.layout.testModelIdDescription',
    defaultMessage: 'Pick a known model or type any Bedrock model ID (including future/unlisted IDs).',
    description: 'Help text under the model ID field in the Test a model ID section.',
  },
  testEnteredText: {
    id: 'modelConfigLimits.layout.testEnteredText',
    defaultMessage: 'Use: "{value}"',
    description:
      'Suggestion at the bottom of the model ID drop-down that uses the text typed as it is. {value} is the text typed, for example us.anthropic.claude-sonnet-5.',
  },
  testEmpty: {
    id: 'modelConfigLimits.layout.testEmpty',
    defaultMessage: 'No matching models in the pricing list — type any model ID to test it',
    description: 'Text in the model ID drop-down when no known model matches what was typed.',
  },
  testAriaLabel: {
    id: 'modelConfigLimits.layout.testAriaLabel',
    defaultMessage: 'Model ID to test',
    description: 'Screen-reader name of the model ID field in the Test a model ID section.',
  },
  matchedHeader: {
    id: 'modelConfigLimits.layout.matchedHeader',
    defaultMessage: 'Matched entry #{entry}',
    description:
      'Header of the success alert in the Test a model ID section. {entry} is the position of the matching row in the list, for example 3.',
  },
  matchedPattern: {
    id: 'modelConfigLimits.layout.matchedPattern',
    defaultMessage: 'Pattern: <code>{pattern}</code>',
    description:
      'Line of the success alert in the Test a model ID section. {pattern} is the regular expression of the matching entry, shown in code style; keep the <code> tags around it.',
  },
  matchedMaxOutput: {
    id: 'modelConfigLimits.layout.matchedMaxOutput',
    defaultMessage: 'Max output tokens: <strong>{value}</strong>',
    description:
      'Part of a line of the success alert in the Test a model ID section. {value} is a token count, for example 64000, shown in bold; keep the <strong> tags.',
  },
  matchedMaxInput: {
    id: 'modelConfigLimits.layout.matchedMaxInput',
    defaultMessage: 'Max input tokens: <strong>{value}</strong>',
    description:
      'Part of a line of the success alert in the Test a model ID section, after the output tokens and a separator. {value} is a token count, for example 200000, shown in bold; keep the <strong> tags.',
  },
  noMatchHeader: {
    id: 'modelConfigLimits.layout.noMatchHeader',
    defaultMessage: 'No matching pattern',
    description: 'Header of the information alert in the Test a model ID section when no entry matches the model ID.',
  },
  noMatchBody: {
    id: 'modelConfigLimits.layout.noMatchBody',
    defaultMessage:
      'No entry matches this model ID. At runtime the Bedrock client omits an explicit max-tokens cap and relies on the model default (self-correcting if the request exceeds the real limit).',
    description: 'Text of the information alert in the Test a model ID section when no entry matches the model ID.',
  },
  skippedInvalid: {
    id: 'modelConfigLimits.layout.skippedInvalid',
    defaultMessage:
      '{count, plural, one {Skipped # entry with an invalid regex (row {rows}) — fix it before saving.} other {Skipped # entries with an invalid regex (rows {rows}) — fix them before saving.}}',
    description:
      'Warning in the Test a model ID section. {count} is the number of entries skipped, for example 2. {rows} is the list of their row numbers, for example "1, 4", or one row number when {count} is 1.',
  },
  noLimitsHeader: {
    id: 'modelConfigLimits.layout.noLimitsHeader',
    defaultMessage: 'No model limits configured',
    description: 'Header of the information alert shown instead of the table when the list has no entries.',
  },
  noLimitsBody: {
    id: 'modelConfigLimits.layout.noLimitsBody',
    defaultMessage: 'No model limit entries have been loaded. Click "Add Pattern" to add entries manually.',
    description:
      'Text of the information alert shown when the list has no entries. "Add Pattern" names the button above the list: keep it identical to that button.',
  },
  colPattern: {
    id: 'modelConfigLimits.layout.colPattern',
    defaultMessage: 'Model ID Pattern (regex)',
    description: 'Column header of the Model Limits table: a regular expression matched against model IDs.',
  },
  colMaxOutput: {
    id: 'modelConfigLimits.layout.colMaxOutput',
    defaultMessage: 'Max Output Tokens',
    description: 'Column header of the Model Limits table: the largest number of output tokens.',
  },
  colMaxInput: {
    id: 'modelConfigLimits.layout.colMaxInput',
    defaultMessage: 'Max Input Tokens',
    description: 'Column header of the Model Limits table: the size of the input context window.',
  },
  colDescription: {
    id: 'modelConfigLimits.layout.colDescription',
    defaultMessage: 'Description',
    description: 'Column header of the Model Limits table: a free-text description of the entry.',
  },
  colActions: {
    id: 'modelConfigLimits.layout.colActions',
    defaultMessage: 'Actions',
    description: 'Column header of the Model Limits table: the move up, move down and delete buttons of each row.',
  },
  ariaPattern: {
    id: 'modelConfigLimits.layout.ariaPattern',
    defaultMessage: 'Model ID pattern',
    description: 'Screen-reader name of the pattern field in each row of the Model Limits table.',
  },
  ariaMaxOutput: {
    id: 'modelConfigLimits.layout.ariaMaxOutput',
    defaultMessage: 'Max output tokens',
    description: 'Screen-reader name of the max output tokens field in each row of the Model Limits table.',
  },
  ariaMaxInput: {
    id: 'modelConfigLimits.layout.ariaMaxInput',
    defaultMessage: 'Max input tokens',
    description: 'Screen-reader name of the max input tokens field in each row of the Model Limits table.',
  },
  ariaDescription: {
    id: 'modelConfigLimits.layout.ariaDescription',
    defaultMessage: 'Description',
    description: 'Screen-reader name of the description field in each row of the Model Limits table.',
  },
  moveUp: {
    id: 'modelConfigLimits.layout.moveUp',
    defaultMessage: 'Move up',
    description: 'Screen-reader name of the icon button that moves a row of the Model Limits table up one position.',
  },
  moveDown: {
    id: 'modelConfigLimits.layout.moveDown',
    defaultMessage: 'Move down',
    description: 'Screen-reader name of the icon button that moves a row of the Model Limits table down one position.',
  },
  deleteEntry: {
    id: 'modelConfigLimits.layout.deleteEntry',
    defaultMessage: 'Delete entry',
    description: 'Screen-reader name of the icon button that deletes a row of the Model Limits table.',
  },
  yamlConvertFailed: {
    id: 'modelConfigLimits.layout.yamlConvertFailed',
    defaultMessage: '# Error converting to YAML',
    description:
      'Text placed in the YAML editor when the limits could not be converted to YAML. It starts with # because that makes it a comment in YAML: keep the #.',
  },
  invalidJson: {
    id: 'modelConfigLimits.layout.invalidJson',
    defaultMessage: 'Invalid JSON: {error}',
    description:
      'Item of the Validation errors alert when the JSON text cannot be read. {error} is the parser message, in English, for example "Unexpected token } in JSON at position 12".',
  },
  invalidYaml: {
    id: 'modelConfigLimits.layout.invalidYaml',
    defaultMessage: 'Invalid YAML: {error}',
    description: 'Item of the Validation errors alert when the YAML text cannot be read. {error} is the parser message, in English.',
  },
  cannotSaveNoList: {
    id: 'modelConfigLimits.layout.cannotSaveNoList',
    defaultMessage: 'Cannot save: expected a top-level "model_limits" list',
    description:
      'Error under the Error saving model limits header. model_limits is the name of a key in the JSON or YAML document and stays as it is.',
  },
  cannotSaveEmptyPattern: {
    id: 'modelConfigLimits.layout.cannotSaveEmptyPattern',
    defaultMessage: 'Cannot save: entry {entry} has an empty pattern',
    description: 'Error under the Error saving model limits header. {entry} is the position of the entry in the list, for example 2.',
  },
  cannotSaveMaxOutput: {
    id: 'modelConfigLimits.layout.cannotSaveMaxOutput',
    defaultMessage: 'Cannot save: entry {entry} ("{pattern}") needs a positive integer max_output_tokens',
    description:
      'Error under the Error saving model limits header. {entry} is the position of the entry, for example 2. {pattern} is its regular expression. max_output_tokens is a key name and stays as it is.',
  },
  cannotSaveMaxInput: {
    id: 'modelConfigLimits.layout.cannotSaveMaxInput',
    defaultMessage: 'Cannot save: entry {entry} ("{pattern}") has an invalid max_input_tokens',
    description:
      'Error under the Error saving model limits header. {entry} is the position of the entry, for example 2. {pattern} is its regular expression. max_input_tokens is a key name and stays as it is.',
  },
  cannotSaveValidation: {
    id: 'modelConfigLimits.layout.cannotSaveValidation',
    defaultMessage: 'Cannot save: model limits contain validation errors',
    description: 'Error under the Error saving model limits header when the JSON or YAML text cannot be read.',
  },
  saveFailed: {
    id: 'modelConfigLimits.layout.saveFailed',
    defaultMessage: 'Failed to save model limits. Please try again.',
    description: 'Error under the Error saving model limits header when the server did not save the limits.',
  },
  restoreFailed: {
    id: 'modelConfigLimits.layout.restoreFailed',
    defaultMessage: 'Failed to restore default model limits. Please try again.',
    description: 'Error under the Error saving model limits header when the server did not restore the defaults.',
  },
  errorDetail: {
    id: 'modelConfigLimits.layout.errorDetail',
    defaultMessage: 'Error: {error}',
    description: 'Error under the Error saving model limits header. {error} is the technical message of an unexpected failure, in English.',
  },
  exportFailed: {
    id: 'modelConfigLimits.layout.exportFailed',
    defaultMessage: 'Export failed: {error}',
    description:
      'Error under the Error saving model limits header when the export file could not be made. {error} is the technical message, in English.',
  },
  invalidFileFormat: {
    id: 'modelConfigLimits.layout.invalidFileFormat',
    defaultMessage: 'Invalid file format: expected a top-level "model_limits" list',
    description:
      'Error under the Import error header when the file has no model_limits list. model_limits is a key name and stays as it is.',
  },
  importFailed: {
    id: 'modelConfigLimits.layout.importFailed',
    defaultMessage: 'Import failed: {error}',
    description: 'Error under the Import error header when the file could not be read. {error} is the parser message, in English.',
  },
});

/**
 * What the YAML view holds when the values cannot be written as YAML. The view words it at render
 * (`yamlConvertFailed`), so the note is in the language chosen now, not the one it was set in.
 */
const YAML_CONVERT_FAILED = '\u0000yaml-convert-failed';

/**
 * A message the page keeps as data and turns into text while it renders, so it follows a
 * language switch. A message formatted when the click happened would stay in the old language.
 */
interface Notice {
  message: MessageDescriptor;
  values?: Record<string, string | number>;
  /** The error `{error}` shows, worded while the page renders: a JSON parser's error when `json`, else any other. */
  cause?: unknown;
  json?: boolean;
}

const notice = (message: MessageDescriptor, values?: Record<string, string | number>): Notice => ({ message, values });

const noticeFor = (message: MessageDescriptor, cause: unknown, json = false): Notice => ({ message, cause, json });

/** A JSON or YAML text the page could not read; `detail` is the parser's own English message. */
interface ValidationError {
  format: 'json' | 'yaml';
  detail: string;
}

interface LimitsTableItem extends ModelLimitEntry {
  index: number;
}

interface MatchResult {
  matched: boolean;
  index?: number;
  entry?: ModelLimitEntry;
  invalidPatternIndexes: number[];
}

/**
 * Resolve which limit entry wins for a model ID, mirroring the backend
 * (idp_common.bedrock.model_utils.get_model_max_output_tokens): the model ID is
 * lowercased and each pattern is applied with regex "search" semantics
 * (unanchored, case-sensitive against the lowered ID) in order — the first
 * match wins. Malformed patterns are skipped, not matched. Uses the JS RegExp
 * engine, which matches Python `re` for the pattern styles used here; exotic
 * constructs could differ, so this is a strong preview, not a guarantee.
 */
const findMatchingEntry = (modelId: string, entries: ModelLimitEntry[]): MatchResult => {
  const idLower = modelId.trim().toLowerCase();
  const invalidPatternIndexes: number[] = [];
  for (let i = 0; i < entries.length; i += 1) {
    const pattern = String(entries[i].pattern ?? '');
    if (!pattern) continue;
    let re: RegExp;
    try {
      re = new RegExp(pattern);
    } catch {
      invalidPatternIndexes.push(i);
      continue;
    }
    if (re.test(idLower)) {
      return { matched: true, index: i, entry: entries[i], invalidPatternIndexes };
    }
  }
  return { matched: false, invalidPatternIndexes };
};

/**
 * Derive the model-ID picklist from the pricing keys (the single, auto-syncing
 * source of real Bedrock model IDs). Pricing entries are named
 * "bedrock/<model-id>"; strip the prefix. Non-bedrock entries (textract/bda)
 * are ignored.
 */
const modelIdsFromPricing = (pricing: unknown): string[] => {
  const list = (pricing as PricingData | null)?.pricing;
  if (!Array.isArray(list)) return [];
  const ids = list
    .map((e) => String(e?.name ?? ''))
    .filter((name) => name.startsWith('bedrock/'))
    .map((name) => name.slice('bedrock/'.length))
    .filter(Boolean);
  return Array.from(new Set(ids)).sort();
};

const ModelConfigLimitsLayout = (): React.JSX.Element => {
  const {
    modelConfigLimits,
    defaultModelConfigLimits,
    loading,
    refreshing,
    error,
    fetchModelConfigLimits,
    updateModelConfigLimits,
    restoreDefaultModelConfigLimits,
  } = useModelConfigLimits();
  const { isAdmin } = useUserRole();
  const { pricing } = usePricing();
  const intl = useIntl();
  const showNotice = (n: Notice): string =>
    intl.formatMessage(
      n.message,
      'cause' in n
        ? { ...n.values, error: n.json ? getJsonValidationError(n.cause as Error, intl) : getErrorMessage(n.cause, intl) }
        : n.values,
    );

  const [testModelId, setTestModelId] = useState('');
  const [formValues, setFormValues] = useState<ModelConfigLimitsFormValues>({ model_limits: [] });
  const [jsonContent, setJsonContent] = useState('');
  const [yamlContent, setYamlContent] = useState('');
  const [isSaving, setIsSaving] = useState(false);
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [saveError, setSaveError] = useState<Notice | null>(null);
  const [validationErrors, setValidationErrors] = useState<ValidationError[]>([]);
  const [viewMode, setViewMode] = useState<ViewMode>('table');
  const [showExportModal, setShowExportModal] = useState(false);
  const [exportFormat, setExportFormat] = useState('yaml');
  const [exportFileName, setExportFileName] = useState('model_config_limits');
  const [importError, setImportError] = useState<Notice | null>(null);
  const [showRestoreModal, setShowRestoreModal] = useState(false);
  const [isRestoring, setIsRestoring] = useState(false);
  const [showAddPatternModal, setShowAddPatternModal] = useState(false);
  const [newEntry, setNewEntry] = useState<ModelLimitEntry>({
    pattern: '',
    max_output_tokens: '',
    max_input_tokens: '',
    description: '',
  });

  // Sync all three representations (form/table, JSON, YAML) from one source object
  const syncAllViews = (values: ModelConfigLimitsFormValues): void => {
    setFormValues(values);
    setJsonContent(JSON.stringify(values, null, 2));
    try {
      setYamlContent(yaml.dump(values));
    } catch (e) {
      console.error('Error converting to YAML:', e);
      setYamlContent(YAML_CONVERT_FAILED);
    }
  };

  // Initialize form values from fetched limits
  useEffect(() => {
    if (modelConfigLimits) {
      syncAllViews(JSON.parse(JSON.stringify(modelConfigLimits)) as ModelConfigLimitsFormValues);
    }
  }, [modelConfigLimits]);

  // Check whether current form values differ from the defaults (order matters)
  const hasCustomizations = (): boolean => {
    const defaults = defaultModelConfigLimits as ModelConfigLimitsFormValues | null;
    if (!defaults?.model_limits || !formValues?.model_limits) return false;
    return JSON.stringify(formValues.model_limits) !== JSON.stringify(defaults.model_limits);
  };

  // Handle changes in the JSON editor
  const handleJsonEditorChange = (value: string | undefined): void => {
    setJsonContent(value ?? '');
    try {
      const parsedValue = JSON.parse(value ?? '') as ModelConfigLimitsFormValues;
      setFormValues(parsedValue);

      try {
        setYamlContent(yaml.dump(parsedValue));
      } catch (yamlErr) {
        console.error('Error converting to YAML:', yamlErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ format: 'json', detail: (e as Error).message }]);
    }
  };

  // Handle changes in the YAML editor
  const handleYamlEditorChange = (value: string | undefined): void => {
    setYamlContent(value ?? '');
    try {
      const parsedValue = yaml.load(value ?? '') as ModelConfigLimitsFormValues;
      setFormValues(parsedValue);

      try {
        setJsonContent(JSON.stringify(parsedValue, null, 2));
      } catch (jsonErr) {
        console.error('Error converting to JSON:', jsonErr);
      }

      setValidationErrors([]);
    } catch (e) {
      setValidationErrors([{ format: 'yaml', detail: (e as Error).message }]);
    }
  };

  // Validate + normalize before save: patterns non-empty, token counts positive integers
  const normalizeForSave = (values: ModelConfigLimitsFormValues): ModelConfigLimitsFormValues | null => {
    if (!values || !Array.isArray(values.model_limits)) {
      setSaveError(notice(messages.cannotSaveNoList));
      return null;
    }
    const normalized: ModelLimitEntry[] = [];
    for (let i = 0; i < values.model_limits.length; i += 1) {
      const entry = values.model_limits[i];
      const pattern = String(entry.pattern ?? '').trim();
      if (!pattern) {
        setSaveError(notice(messages.cannotSaveEmptyPattern, { entry: i + 1 }));
        return null;
      }
      const maxOutput = Number(entry.max_output_tokens);
      if (!Number.isInteger(maxOutput) || maxOutput <= 0) {
        setSaveError(notice(messages.cannotSaveMaxOutput, { entry: i + 1, pattern }));
        return null;
      }
      const result: ModelLimitEntry = { pattern, max_output_tokens: maxOutput };
      if (entry.max_input_tokens != null && String(entry.max_input_tokens).trim() !== '') {
        const maxInput = Number(entry.max_input_tokens);
        if (!Number.isInteger(maxInput) || maxInput <= 0) {
          setSaveError(notice(messages.cannotSaveMaxInput, { entry: i + 1, pattern }));
          return null;
        }
        result.max_input_tokens = maxInput;
      }
      if (entry.description != null && String(entry.description).trim() !== '') {
        result.description = String(entry.description).trim();
      }
      if (entry.reference != null && String(entry.reference).trim() !== '') {
        result.reference = String(entry.reference).trim();
      }
      normalized.push(result);
    }
    return { model_limits: normalized };
  };

  const handleSave = async () => {
    if (validationErrors.length > 0) {
      setSaveError(notice(messages.cannotSaveValidation));
      return;
    }

    setSaveSuccess(false);
    setSaveError(null);

    const normalized = normalizeForSave(formValues);
    if (!normalized) return;

    setIsSaving(true);
    try {
      const success = await updateModelConfigLimits(normalized);

      if (success) {
        setSaveSuccess(true);
        setTimeout(() => setSaveSuccess(false), 5000);
      } else {
        setSaveError(notice(messages.saveFailed));
      }
    } catch (err) {
      console.error('Save error:', err);
      setSaveError(noticeFor(messages.errorDetail, err));
    } finally {
      setIsSaving(false);
    }
  };

  const handleRestoreAllDefaults = async () => {
    setIsRestoring(true);
    setSaveSuccess(false);
    setSaveError(null);

    try {
      const success = await restoreDefaultModelConfigLimits();

      if (success) {
        setSaveSuccess(true);
        setShowRestoreModal(false);
        setTimeout(() => setSaveSuccess(false), 5000);
      } else {
        setSaveError(notice(messages.restoreFailed));
      }
    } catch (err) {
      console.error('Restore error:', err);
      setSaveError(noticeFor(messages.errorDetail, err));
    } finally {
      setIsRestoring(false);
    }
  };

  const handleAddPattern = () => {
    const pattern = newEntry.pattern.trim();
    const maxOutput = Number(newEntry.max_output_tokens);
    if (!pattern || !Number.isInteger(maxOutput) || maxOutput <= 0) {
      return;
    }

    const entry: ModelLimitEntry = { pattern, max_output_tokens: maxOutput };
    if (newEntry.max_input_tokens != null && String(newEntry.max_input_tokens).trim() !== '') {
      const maxInput = Number(newEntry.max_input_tokens);
      if (Number.isInteger(maxInput) && maxInput > 0) {
        entry.max_input_tokens = maxInput;
      }
    }
    if (newEntry.description && String(newEntry.description).trim()) {
      entry.description = String(newEntry.description).trim();
    }

    const newFormValues = JSON.parse(JSON.stringify(formValues)) as ModelConfigLimitsFormValues;
    if (!Array.isArray(newFormValues.model_limits)) {
      newFormValues.model_limits = [];
    }
    // Prepend: new (more specific) patterns must precede broader ones to match first
    newFormValues.model_limits.unshift(entry);
    syncAllViews(newFormValues);

    setShowAddPatternModal(false);
    setNewEntry({ pattern: '', max_output_tokens: '', max_input_tokens: '', description: '' });
  };

  const handleExport = () => {
    try {
      let content;
      let mimeType;
      let fileExtension;

      if (exportFormat === 'yaml') {
        content = yaml.dump(formValues);
        mimeType = 'text/yaml';
        fileExtension = 'yaml';
      } else {
        content = JSON.stringify(formValues, null, 2);
        mimeType = 'application/json';
        fileExtension = 'json';
      }

      const blob = new Blob([content], { type: mimeType });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${exportFileName}.${fileExtension}`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setShowExportModal(false);
    } catch (err) {
      setSaveError(noticeFor(messages.exportFailed, err));
    }
  };

  const handleImport = (event: React.ChangeEvent<HTMLInputElement>): void => {
    const file = event.target.files?.[0];
    if (!file) return;

    const reader = new FileReader();
    reader.onload = (e: ProgressEvent<FileReader>) => {
      try {
        setImportError(null);
        const content = e.target?.result as string;

        const imported = file.name.endsWith('.yaml') || file.name.endsWith('.yml') ? yaml.load(content) : JSON.parse(content);

        if (imported && typeof imported === 'object' && Array.isArray((imported as ModelConfigLimitsFormValues).model_limits)) {
          syncAllViews(imported as ModelConfigLimitsFormValues);
          setSaveSuccess(false);
          setSaveError(null);
          setValidationErrors([]);
        } else {
          setImportError(notice(messages.invalidFileFormat));
        }
      } catch (err) {
        setImportError(noticeFor(messages.importFailed, err, !(file.name.endsWith('.yaml') || file.name.endsWith('.yml'))));
      }
    };
    reader.readAsText(file);
    event.target.value = '';
  };

  // Update a field of the entry at the given position
  const updateEntryField = (index: number, field: keyof ModelLimitEntry, value: string): void => {
    const newFormValues = JSON.parse(JSON.stringify(formValues)) as ModelConfigLimitsFormValues;
    const entry = newFormValues.model_limits?.[index];
    if (entry) {
      (entry as unknown as Record<string, unknown>)[field] = value;
      syncAllViews(newFormValues);
    }
  };

  // Move an entry up or down (order is first-match-wins, so position matters)
  const moveEntry = (index: number, direction: -1 | 1): void => {
    const newFormValues = JSON.parse(JSON.stringify(formValues)) as ModelConfigLimitsFormValues;
    const list = newFormValues.model_limits;
    const target = index + direction;
    if (!list || target < 0 || target >= list.length) return;
    [list[index], list[target]] = [list[target], list[index]];
    syncAllViews(newFormValues);
  };

  const handleDeleteEntry = (index: number): void => {
    const newFormValues = JSON.parse(JSON.stringify(formValues)) as ModelConfigLimitsFormValues;
    newFormValues.model_limits = (newFormValues.model_limits || []).filter((_, i) => i !== index);
    syncAllViews(newFormValues);
  };

  if (loading) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Box textAlign="center" padding="l">
          <Spinner size="large" />
          <Box padding="s">{intl.formatMessage(messages.loading)}</Box>
        </Box>
      </Container>
    );
  }

  if (error) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Alert type="error" header={intl.formatMessage(messages.loadErrorHeader)}>
          <SpaceBetween size="s">
            <div>{error}</div>
            <Box>
              <Button {...({ onClick: fetchModelConfigLimits } as Record<string, unknown>)} variant="primary">
                {intl.formatMessage(messages.retry)}
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  if (!modelConfigLimits) {
    return (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.title)}</Header>}>
        <Alert type="error" header={intl.formatMessage(messages.unavailableHeader)}>
          <SpaceBetween size="s">
            <div>{intl.formatMessage(messages.unavailableBody)}</div>
            <Box>
              <Button {...({ onClick: fetchModelConfigLimits } as Record<string, unknown>)} variant="primary">
                {intl.formatMessage(messages.retry)}
              </Button>
            </Box>
          </SpaceBetween>
        </Alert>
      </Container>
    );
  }

  const items: LimitsTableItem[] = (formValues.model_limits || []).map((entry, index) => ({ ...entry, index }));

  // Model-ID tester: picklist sourced from the pricing keys (real Bedrock IDs),
  // matched against the CURRENT (possibly unsaved) list using the backend logic.
  const modelIdOptions = modelIdsFromPricing(pricing).map((id) => ({ value: id }));
  const trimmedTestId = testModelId.trim();
  const testResult = trimmedTestId ? findMatchingEntry(trimmedTestId, formValues.model_limits || []) : null;

  return (
    <>
      {/* Add Pattern Modal */}
      <Modal
        visible={showAddPatternModal}
        onDismiss={() => {
          setShowAddPatternModal(false);
          setNewEntry({ pattern: '', max_output_tokens: '', max_input_tokens: '', description: '' });
        }}
        header={intl.formatMessage(messages.addModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => {
                  setShowAddPatternModal(false);
                  setNewEntry({ pattern: '', max_output_tokens: '', max_input_tokens: '', description: '' });
                }}
              >
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                onClick={handleAddPattern}
                disabled={!newEntry.pattern.trim() || !(Number(newEntry.max_output_tokens) > 0)}
              >
                {intl.formatMessage(messages.add)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <FormField label={intl.formatMessage(messages.patternLabel)} description={intl.formatMessage(messages.patternDescription)}>
            <Input
              value={newEntry.pattern}
              onChange={({ detail }) => setNewEntry({ ...newEntry, pattern: detail.value })}
              placeholder="claude-sonnet-4-5"
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.maxOutputLabel)} description={intl.formatMessage(messages.maxOutputDescription)}>
            <Input
              type="number"
              value={String(newEntry.max_output_tokens ?? '')}
              onChange={({ detail }) => setNewEntry({ ...newEntry, max_output_tokens: detail.value })}
              placeholder="64000"
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.maxInputLabel)} description={intl.formatMessage(messages.maxInputDescription)}>
            <Input
              type="number"
              value={String(newEntry.max_input_tokens ?? '')}
              onChange={({ detail }) => setNewEntry({ ...newEntry, max_input_tokens: detail.value })}
              placeholder="200000"
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.descriptionLabel)}>
            <Input
              value={String(newEntry.description ?? '')}
              onChange={({ detail }) => setNewEntry({ ...newEntry, description: detail.value })}
              placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      {/* Restore All Defaults Confirmation Modal */}
      <Modal
        visible={showRestoreModal}
        onDismiss={() => setShowRestoreModal(false)}
        header={intl.formatMessage(messages.restoreModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowRestoreModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" onClick={handleRestoreAllDefaults} loading={isRestoring}>
                {intl.formatMessage(messages.restoreConfirm)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Box variant="span">{intl.formatMessage(messages.restoreBody)}</Box>
      </Modal>

      {/* Export Modal */}
      <Modal
        visible={showExportModal}
        onDismiss={() => setShowExportModal(false)}
        header={intl.formatMessage(messages.exportModalHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowExportModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" onClick={handleExport}>
                {intl.formatMessage(messages.exportConfirm)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <FormField label={intl.formatMessage(messages.fileFormat)}>
            <RadioGroup
              value={exportFormat}
              onChange={({ detail }) => setExportFormat(detail.value)}
              items={[
                { value: 'yaml', label: 'YAML' },
                { value: 'json', label: 'JSON' },
              ]}
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.fileName)}>
            <Input value={exportFileName} onChange={({ detail }) => setExportFileName(detail.value)} placeholder="model_config_limits" />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Container
        header={
          <Header
            variant="h2"
            description={<FormattedMessage {...messages.pageDescription} values={{ strong: (chunks) => <strong>{chunks}</strong> }} />}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <ViewModeDropdown value={viewMode} modes={VIEW_MODES} onChange={setViewMode} />
                <Button variant="normal" onClick={() => setShowExportModal(true)}>
                  {intl.formatMessage(messages.export)}
                </Button>
                {isAdmin && (
                  <>
                    <Button variant="normal" onClick={() => document.getElementById('import-model-limits-file')?.click()}>
                      {intl.formatMessage(messages.import)}
                    </Button>
                    <input
                      id="import-model-limits-file"
                      type="file"
                      accept=".json,.yaml,.yml"
                      style={{ display: 'none' }}
                      onChange={handleImport}
                    />
                    <Button variant="normal" onClick={() => setShowAddPatternModal(true)}>
                      {intl.formatMessage(messages.addPattern)}
                    </Button>
                    <Button variant="normal" onClick={() => setShowRestoreModal(true)} disabled={!hasCustomizations()}>
                      {intl.formatMessage(messages.restoreAll)}
                    </Button>
                    <Button variant="primary" onClick={handleSave} loading={isSaving}>
                      {intl.formatMessage(messages.save)}
                    </Button>
                  </>
                )}
              </SpaceBetween>
            }
          >
            {isAdmin ? intl.formatMessage(messages.headingAdmin) : intl.formatMessage(messages.headingViewer)}
          </Header>
        }
      >
        <Form>
          {refreshing && (
            <Alert type="info" header={intl.formatMessage(messages.syncingHeader)}>
              <Box {...({ display: 'flex', alignItems: 'center' } as Record<string, unknown>)}>
                <Spinner {...({ size: 'normal' } as Record<string, unknown>)} />
                <Box margin={{ left: 's' }}>{intl.formatMessage(messages.syncingBody)}</Box>
              </Box>
            </Alert>
          )}

          {saveSuccess && (
            <Alert type="success" dismissible onDismiss={() => setSaveSuccess(false)} header={intl.formatMessage(messages.savedHeader)}>
              {intl.formatMessage(messages.savedBody)}
            </Alert>
          )}

          {saveError && (
            <Alert type="error" dismissible onDismiss={() => setSaveError(null)} header={intl.formatMessage(messages.saveErrorHeader)}>
              {showNotice(saveError)}
            </Alert>
          )}

          {importError && (
            <Alert type="error" dismissible onDismiss={() => setImportError(null)} header={intl.formatMessage(messages.importErrorHeader)}>
              {showNotice(importError)}
            </Alert>
          )}

          {validationErrors.length > 0 && (
            <Alert type="warning" header={intl.formatMessage(messages.validationHeader)}>
              <ul>
                {validationErrors.map((e, index) => (
                  // eslint-disable-next-line react/no-array-index-key
                  <li key={index}>
                    {intl.formatMessage(e.format === 'json' ? messages.invalidJson : messages.invalidYaml, {
                      error: e.format === 'json' ? getJsonValidationError({ message: e.detail, toString: () => e.detail }, intl) : e.detail,
                    })}
                  </li>
                ))}
              </ul>
            </Alert>
          )}

          <Box padding="s">
            <ExpandableSection
              headerText={intl.formatMessage(messages.testHeader)}
              headerDescription={intl.formatMessage(messages.testDescription)}
              variant="container"
            >
              <SpaceBetween size="s">
                <FormField
                  label={intl.formatMessage(messages.testModelIdLabel)}
                  description={intl.formatMessage(messages.testModelIdDescription)}
                >
                  <Autosuggest
                    value={testModelId}
                    onChange={({ detail }) => setTestModelId(detail.value)}
                    options={modelIdOptions}
                    enteredTextLabel={(value) => intl.formatMessage(messages.testEnteredText, { value })}
                    placeholder="us.anthropic.claude-sonnet-5"
                    filteringType="auto"
                    empty={intl.formatMessage(messages.testEmpty)}
                    ariaLabel={intl.formatMessage(messages.testAriaLabel)}
                  />
                </FormField>

                {testResult && testResult.matched && testResult.entry && (
                  <Alert type="success" header={intl.formatMessage(messages.matchedHeader, { entry: (testResult.index ?? 0) + 1 })}>
                    <SpaceBetween size="xxs">
                      <div>
                        <FormattedMessage
                          {...messages.matchedPattern}
                          values={{ code: (chunks) => <code>{chunks}</code>, pattern: testResult.entry.pattern }}
                        />
                      </div>
                      <div>
                        <FormattedMessage
                          {...messages.matchedMaxOutput}
                          values={{ strong: (chunks) => <strong>{chunks}</strong>, value: String(testResult.entry.max_output_tokens) }}
                        />
                        {testResult.entry.max_input_tokens != null && String(testResult.entry.max_input_tokens).trim() !== '' && (
                          <>
                            {'  ·  '}
                            <FormattedMessage
                              {...messages.matchedMaxInput}
                              values={{ strong: (chunks) => <strong>{chunks}</strong>, value: String(testResult.entry.max_input_tokens) }}
                            />
                          </>
                        )}
                      </div>
                      {testResult.entry.description && <Box color="text-body-secondary">{String(testResult.entry.description)}</Box>}
                    </SpaceBetween>
                  </Alert>
                )}

                {testResult && !testResult.matched && (
                  <Alert type="info" header={intl.formatMessage(messages.noMatchHeader)}>
                    {intl.formatMessage(messages.noMatchBody)}
                  </Alert>
                )}

                {testResult && testResult.invalidPatternIndexes.length > 0 && (
                  <StatusIndicator type="warning">
                    {intl.formatMessage(messages.skippedInvalid, {
                      count: testResult.invalidPatternIndexes.length,
                      rows: testResult.invalidPatternIndexes.map((i) => i + 1).join(', '),
                    })}
                  </StatusIndicator>
                )}
              </SpaceBetween>
            </ExpandableSection>

            {viewMode === 'table' && (
              <SpaceBetween size="l">
                {items.length === 0 ? (
                  <Alert type="info" header={intl.formatMessage(messages.noLimitsHeader)}>
                    <Box>{intl.formatMessage(messages.noLimitsBody)}</Box>
                  </Alert>
                ) : (
                  <Table
                    columnDefinitions={[
                      {
                        id: 'order',
                        header: '#',
                        cell: (item: LimitsTableItem) => <span>{item.index + 1}</span>,
                        width: 60,
                      },
                      {
                        id: 'pattern',
                        header: intl.formatMessage(messages.colPattern),
                        cell: (item: LimitsTableItem) => (
                          <Input
                            type="text"
                            value={String(item.pattern ?? '')}
                            onChange={({ detail }) => updateEntryField(item.index, 'pattern', detail.value)}
                            disabled={!isAdmin}
                            readOnly={!isAdmin}
                            ariaLabel={intl.formatMessage(messages.ariaPattern)}
                          />
                        ),
                        width: 320,
                      },
                      {
                        id: 'maxOutput',
                        header: intl.formatMessage(messages.colMaxOutput),
                        cell: (item: LimitsTableItem) => (
                          <Input
                            type="number"
                            value={String(item.max_output_tokens ?? '')}
                            onChange={({ detail }) => updateEntryField(item.index, 'max_output_tokens', detail.value)}
                            disabled={!isAdmin}
                            readOnly={!isAdmin}
                            ariaLabel={intl.formatMessage(messages.ariaMaxOutput)}
                          />
                        ),
                        width: 170,
                      },
                      {
                        id: 'maxInput',
                        header: intl.formatMessage(messages.colMaxInput),
                        cell: (item: LimitsTableItem) => (
                          <Input
                            type="number"
                            value={String(item.max_input_tokens ?? '')}
                            onChange={({ detail }) => updateEntryField(item.index, 'max_input_tokens', detail.value)}
                            disabled={!isAdmin}
                            readOnly={!isAdmin}
                            ariaLabel={intl.formatMessage(messages.ariaMaxInput)}
                          />
                        ),
                        width: 170,
                      },
                      {
                        id: 'description',
                        header: intl.formatMessage(messages.colDescription),
                        cell: (item: LimitsTableItem) => (
                          <Input
                            type="text"
                            value={String(item.description ?? '')}
                            onChange={({ detail }) => updateEntryField(item.index, 'description', detail.value)}
                            disabled={!isAdmin}
                            readOnly={!isAdmin}
                            ariaLabel={intl.formatMessage(messages.ariaDescription)}
                          />
                        ),
                        width: 280,
                      },
                      {
                        id: 'actions',
                        header: intl.formatMessage(messages.colActions),
                        cell: (item: LimitsTableItem) => (
                          <SpaceBetween direction="horizontal" size="xs">
                            <Button
                              variant="icon"
                              iconName="angle-up"
                              onClick={() => moveEntry(item.index, -1)}
                              disabled={!isAdmin || item.index === 0}
                              ariaLabel={intl.formatMessage(messages.moveUp)}
                            />
                            <Button
                              variant="icon"
                              iconName="angle-down"
                              onClick={() => moveEntry(item.index, 1)}
                              disabled={!isAdmin || item.index === items.length - 1}
                              ariaLabel={intl.formatMessage(messages.moveDown)}
                            />
                            <Button
                              variant="icon"
                              iconName="remove"
                              onClick={() => handleDeleteEntry(item.index)}
                              disabled={!isAdmin}
                              ariaLabel={intl.formatMessage(messages.deleteEntry)}
                            />
                          </SpaceBetween>
                        ),
                        width: 140,
                      },
                    ]}
                    items={items}
                    variant="embedded"
                    stripedRows
                    sortingDisabled
                  />
                )}
              </SpaceBetween>
            )}

            {viewMode === 'json' && (
              <Editor
                height="70vh"
                defaultLanguage="json"
                value={jsonContent}
                onChange={isAdmin ? handleJsonEditorChange : undefined}
                options={{
                  minimap: { enabled: false },
                  formatOnPaste: true,
                  formatOnType: true,
                  automaticLayout: true,
                  scrollBeyondLastLine: false,
                  folding: true,
                  lineNumbers: 'on',
                  renderLineHighlight: 'all',
                  tabSize: 2,
                  readOnly: !isAdmin,
                }}
              />
            )}

            {viewMode === 'yaml' && (
              <Box>
                <Editor
                  height="70vh"
                  defaultLanguage="yaml"
                  value={yamlContent === YAML_CONVERT_FAILED ? intl.formatMessage(messages.yamlConvertFailed) : yamlContent}
                  onChange={isAdmin ? handleYamlEditorChange : undefined}
                  options={{
                    minimap: { enabled: false },
                    formatOnPaste: true,
                    formatOnType: true,
                    automaticLayout: true,
                    scrollBeyondLastLine: false,
                    folding: true,
                    lineNumbers: 'on',
                    renderLineHighlight: 'all',
                    tabSize: 2,
                    readOnly: !isAdmin,
                  }}
                />
              </Box>
            )}
          </Box>
        </Form>
      </Container>
    </>
  );
};

export default ModelConfigLimitsLayout;
