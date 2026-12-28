// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Shared state + fields for synthetic test-set generation, rendered identically by
 * the create-test-set wizard and by the standalone modal that serves the Schema
 * Builder deep-link (`?generate=1&version=…&className=…`).
 *
 * Returns the fields plus validity, the live cost estimate and submit. Submit
 * lives here, not in the containers, so the two paths cannot diverge on what they
 * send to the generator.
 */

import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Checkbox,
  FormField,
  Input,
  RadioGroup,
  SegmentedControl,
  Select,
  SpaceBetween,
  Textarea,
  Tiles,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import useSyntheticDataGenerator from '../../hooks/use-synthetic-data-generator';
import type { CostEstimate } from '../../hooks/use-synthetic-data-generator';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { generateClient } from '../../api/client-shim';
import { getTestSets } from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { useFormatters } from '../../i18n/format';

const client = generateClient();

type Limits = { readonly min: number; readonly max: number };

const messages = defineMessages<{
  summarySource: NoMessageValues;
  modePrompt: NoMessageValues;
  modeConfig: NoMessageValues;
  summaryDescription: NoMessageValues;
  summaryProfile: NoMessageValues;
  summaryClass: NoMessageValues;
  summaryDestination: NoMessageValues;
  destinationNew: { readonly name: string };
  destinationExisting: { readonly name: string };
  summaryDocuments: NoMessageValues;
  summaryQuality: NoMessageValues;
  qualityHigher: NoMessageValues;
  qualityFaster: NoMessageValues;
  summaryAugment: NoMessageValues;
  augmentOn: NoMessageValues;
  augmentOff: NoMessageValues;
  summaryEstimate: NoMessageValues;
  calculating: NoMessageValues;
  estimate: { readonly costLow: string; readonly costHigh: string; readonly minutesLow: number; readonly minutesHigh: number };
  modeQuestion: NoMessageValues;
  modePromptDescription: NoMessageValues;
  modeConfigDescription: NoMessageValues;
  promptLabel: NoMessageValues;
  promptDescription: NoMessageValues;
  promptPlaceholder: NoMessageValues;
  promptClassLabel: NoMessageValues;
  promptClassDescription: NoMessageValues;
  promptClassPlaceholder: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  classLabel: NoMessageValues;
  classDescription: NoMessageValues;
  classPlaceholder: NoMessageValues;
  classPlaceholderNoProfile: NoMessageValues;
  classEmpty: NoMessageValues;
  classLoading: NoMessageValues;
  scenarioLabel: NoMessageValues;
  scenarioDescription: NoMessageValues;
  suggest: NoMessageValues;
  scenarioPlaceholder: NoMessageValues;
  suggestions: NoMessageValues;
  destinationLabel: NoMessageValues;
  destinationDescription: NoMessageValues;
  destinationNewOption: NoMessageValues;
  destinationExistingOption: NoMessageValues;
  testSetsLoadFailed: NoMessageValues;
  nameTaken: NoMessageValues;
  nameRules: NoMessageValues;
  newNamePlaceholder: NoMessageValues;
  existingPlaceholder: NoMessageValues;
  existingEmpty: NoMessageValues;
  existingLoading: NoMessageValues;
  countLabel: NoMessageValues;
  countDescription: Limits;
  countError: Limits;
  qualityLabel: NoMessageValues;
  qualityDescription: NoMessageValues;
  augmentLabel: NoMessageValues;
  augmentDescription: NoMessageValues;
  augmentCheckbox: NoMessageValues;
  costNote: NoMessageValues;
  costNoteWithEstimate: { readonly estimate: string };
  generationFailed: NoMessageValues;
}>({
  summarySource: {
    id: 'testStudio.generateSyntheticForm.summarySource',
    defaultMessage: 'Source',
    description: 'Label of a value on the review step of synthetic document generation: what the documents are based on.',
  },
  modePrompt: {
    id: 'testStudio.generateSyntheticForm.modePrompt',
    defaultMessage: 'From a description',
    description:
      'Title of a tile of the Generate synthetic documents form, and the Source value on review: the documents are based on a description the user writes.',
  },
  modeConfig: {
    id: 'testStudio.generateSyntheticForm.modeConfig',
    defaultMessage: 'From a configuration',
    description:
      'Title of a tile of the Generate synthetic documents form, and the Source value on review: the documents are based on a document class of a configuration profile.',
  },
  summaryDescription: {
    id: 'testStudio.generateSyntheticForm.summaryDescription',
    defaultMessage: 'Description',
    description: 'Label of a value on the review step of synthetic document generation: the description of the document type entered.',
  },
  summaryProfile: {
    id: 'testStudio.generateSyntheticForm.summaryProfile',
    defaultMessage: 'Configuration profile',
    description: 'Label of a value on the review step of synthetic document generation: the configuration profile chosen.',
  },
  summaryClass: {
    id: 'testStudio.generateSyntheticForm.summaryClass',
    defaultMessage: 'Document class',
    description: 'Label of a value on the review step of synthetic document generation: the document class chosen.',
  },
  summaryDestination: {
    id: 'testStudio.generateSyntheticForm.summaryDestination',
    defaultMessage: 'Destination',
    description: 'Label of a value on the review step of synthetic document generation: the test set the documents go to.',
  },
  destinationNew: {
    id: 'testStudio.generateSyntheticForm.destinationNew',
    defaultMessage: 'New test set "{name}"',
    description:
      'Destination value on the review step of synthetic document generation when a new test set is created. {name} is the name entered, or a dash when none is.',
  },
  destinationExisting: {
    id: 'testStudio.generateSyntheticForm.destinationExisting',
    defaultMessage: 'Add to "{name}"',
    description:
      'Destination value on the review step of synthetic document generation when the documents go to an existing test set. {name} is that set’s name, or a dash when none is chosen.',
  },
  summaryDocuments: {
    id: 'testStudio.generateSyntheticForm.summaryDocuments',
    defaultMessage: 'Documents',
    description: 'Label of a value on the review step of synthetic document generation: the number of documents to generate.',
  },
  summaryQuality: {
    id: 'testStudio.generateSyntheticForm.summaryQuality',
    defaultMessage: 'Quality',
    description: 'Label of a value on the review step of synthetic document generation: the quality chosen (faster or higher quality).',
  },
  qualityHigher: {
    id: 'testStudio.generateSyntheticForm.qualityHigher',
    defaultMessage: 'Higher quality',
    description:
      'Option of the Quality control of the Generate synthetic documents form, and its value on review: more generation and critique passes. Short: a segmented control button.',
  },
  qualityFaster: {
    id: 'testStudio.generateSyntheticForm.qualityFaster',
    defaultMessage: 'Faster',
    description:
      'Option of the Quality control of the Generate synthetic documents form, and its value on review: fewer passes, quicker and cheaper. Short: a segmented control button.',
  },
  summaryAugment: {
    id: 'testStudio.generateSyntheticForm.summaryAugment',
    defaultMessage: 'Scan/fax effects',
    description:
      'Label of a value on the review step of synthetic document generation: whether the documents are aged with scan, fax or photocopy artifacts.',
  },
  augmentOn: {
    id: 'testStudio.generateSyntheticForm.augmentOn',
    defaultMessage: 'On',
    description: 'Value of "Scan/fax effects" on the review step of synthetic document generation: the effects are applied.',
  },
  augmentOff: {
    id: 'testStudio.generateSyntheticForm.augmentOff',
    defaultMessage: 'Off',
    description: 'Value of "Scan/fax effects" on the review step of synthetic document generation: the effects are not applied.',
  },
  summaryEstimate: {
    id: 'testStudio.generateSyntheticForm.summaryEstimate',
    defaultMessage: 'Estimated cost and time',
    description: 'Label of a value on the review step of synthetic document generation: the cost and time the generator estimates.',
  },
  calculating: {
    id: 'testStudio.generateSyntheticForm.calculating',
    defaultMessage: 'calculating…',
    description:
      'Value of "Estimated cost and time" on the review step of synthetic document generation while the estimate has not arrived. Lower case in English.',
  },
  estimate: {
    id: 'testStudio.generateSyntheticForm.estimate',
    defaultMessage: '{costLow}–{costHigh} · ~{minutesLow, number}–{minutesHigh, number} min',
    description:
      'Estimated cost and time of synthetic document generation, for example "US$2–US$4 · ~3–6 min". {costLow} and {costHigh} are US dollar amounts, already formatted; {minutesLow} and {minutesHigh} are numbers of minutes. ~ means about; min abbreviates minutes.',
  },
  modeQuestion: {
    id: 'testStudio.generateSyntheticForm.modeQuestion',
    defaultMessage: 'What should the generator base documents on?',
    description: 'Label above the two source tiles of the Generate synthetic documents form.',
  },
  modePromptDescription: {
    id: 'testStudio.generateSyntheticForm.modePromptDescription',
    defaultMessage: 'Describe the document type in words. Best when you have no configuration for it yet.',
    description: 'Description of the "From a description" tile of the Generate synthetic documents form.',
  },
  modeConfigDescription: {
    id: 'testStudio.generateSyntheticForm.modeConfigDescription',
    defaultMessage: "Use an existing configuration profile's document class, so labels match your extraction schema.",
    description: 'Description of the "From a configuration" tile of the Generate synthetic documents form.',
  },
  promptLabel: {
    id: 'testStudio.generateSyntheticForm.promptLabel',
    defaultMessage: 'Document type description',
    description: 'Label of the text area of the Generate synthetic documents form where the user describes the document type.',
  },
  promptDescription: {
    id: 'testStudio.generateSyntheticForm.promptDescription',
    defaultMessage: 'Describe the document type and the fields to extract.',
    description: 'Help under the "Document type description" text area of the Generate synthetic documents form.',
  },
  promptPlaceholder: {
    id: 'testStudio.generateSyntheticForm.promptPlaceholder',
    defaultMessage: 'e.g. Employee payslips with employee name, pay period, gross pay, and net pay',
    description:
      'Placeholder of the "Document type description" text area of the Generate synthetic documents form: an example description.',
  },
  promptClassLabel: {
    id: 'testStudio.generateSyntheticForm.promptClassLabel',
    defaultMessage: 'Document class name — optional',
    description: 'Label of the optional document class name field of the Generate synthetic documents form ("From a description").',
  },
  promptClassDescription: {
    id: 'testStudio.generateSyntheticForm.promptClassDescription',
    defaultMessage: 'Defaults to a name inferred from the description.',
    description: 'Help under the "Document class name" field of the Generate synthetic documents form.',
  },
  promptClassPlaceholder: {
    id: 'testStudio.generateSyntheticForm.promptClassPlaceholder',
    defaultMessage: 'Payslip',
    description:
      'Placeholder of the "Document class name" field of the Generate synthetic documents form: an example class name that matches the example description (a payslip).',
  },
  profileLabel: {
    id: 'testStudio.generateSyntheticForm.profileLabel',
    defaultMessage: 'Configuration profile',
    description: 'Label of the configuration profile drop-down of the Generate synthetic documents form ("From a configuration").',
  },
  profileDescription: {
    id: 'testStudio.generateSyntheticForm.profileDescription',
    defaultMessage: 'The profile whose document class defines the fields to generate.',
    description: 'Help under the "Configuration profile" drop-down of the Generate synthetic documents form.',
  },
  profilePlaceholder: {
    id: 'testStudio.generateSyntheticForm.profilePlaceholder',
    defaultMessage: 'Select a configuration profile',
    description: 'Placeholder of the "Configuration profile" drop-down of the Generate synthetic documents form.',
  },
  classLabel: {
    id: 'testStudio.generateSyntheticForm.classLabel',
    defaultMessage: 'Document class',
    description: 'Label of the document class drop-down of the Generate synthetic documents form ("From a configuration").',
  },
  classDescription: {
    id: 'testStudio.generateSyntheticForm.classDescription',
    defaultMessage: 'Which class from that profile to generate documents for.',
    description: 'Help under the "Document class" drop-down of the Generate synthetic documents form.',
  },
  classPlaceholder: {
    id: 'testStudio.generateSyntheticForm.classPlaceholder',
    defaultMessage: 'Select a document class',
    description: 'Placeholder of the "Document class" drop-down of the Generate synthetic documents form once a profile is chosen.',
  },
  classPlaceholderNoProfile: {
    id: 'testStudio.generateSyntheticForm.classPlaceholderNoProfile',
    defaultMessage: 'Select a configuration profile first',
    description:
      'Placeholder of the disabled "Document class" drop-down of the Generate synthetic documents form while no profile is chosen.',
  },
  classEmpty: {
    id: 'testStudio.generateSyntheticForm.classEmpty',
    defaultMessage: 'No document classes in this profile',
    description: 'Text of the open "Document class" drop-down of the Generate synthetic documents form when the profile defines no class.',
  },
  classLoading: {
    id: 'testStudio.generateSyntheticForm.classLoading',
    defaultMessage: 'Loading document classes',
    description: 'Text of the open "Document class" drop-down of the Generate synthetic documents form while the classes load.',
  },
  scenarioLabel: {
    id: 'testStudio.generateSyntheticForm.scenarioLabel',
    defaultMessage: 'Scenario — optional',
    description: 'Label of the optional scenario field of the Generate synthetic documents form.',
  },
  scenarioDescription: {
    id: 'testStudio.generateSyntheticForm.scenarioDescription',
    defaultMessage:
      'A high-level theme the generator diversifies into distinct documents (e.g. small-business owners in retail, or travel-heavy expense reports).',
    description: 'Help under the Scenario field of the Generate synthetic documents form.',
  },
  suggest: {
    id: 'testStudio.generateSyntheticForm.suggest',
    defaultMessage: 'Suggest',
    description:
      'Button beside the Scenario field of the Generate synthetic documents form that asks the generator to suggest scenarios. Short.',
  },
  scenarioPlaceholder: {
    id: 'testStudio.generateSyntheticForm.scenarioPlaceholder',
    defaultMessage: 'Leave blank for a general mix, or describe a theme to focus the documents.',
    description: 'Placeholder of the Scenario field of the Generate synthetic documents form.',
  },
  suggestions: {
    id: 'testStudio.generateSyntheticForm.suggestions',
    defaultMessage: 'Suggestions (click to use):',
    description:
      'Heading above the scenarios the generator suggested, under the Scenario field of the Generate synthetic documents form; each suggestion is a link that fills the field.',
  },
  destinationLabel: {
    id: 'testStudio.generateSyntheticForm.destinationLabel',
    defaultMessage: 'Test set destination',
    description: 'Label of the destination choice of the Generate synthetic documents form.',
  },
  destinationDescription: {
    id: 'testStudio.generateSyntheticForm.destinationDescription',
    defaultMessage: 'Create a new test set, or add the generated documents to an existing one.',
    description: 'Help under the "Test set destination" choice of the Generate synthetic documents form.',
  },
  destinationNewOption: {
    id: 'testStudio.generateSyntheticForm.destinationNewOption',
    defaultMessage: 'Create new test set',
    description: 'Radio button of the "Test set destination" choice of the Generate synthetic documents form.',
  },
  destinationExistingOption: {
    id: 'testStudio.generateSyntheticForm.destinationExistingOption',
    defaultMessage: 'Add to existing test set',
    description: 'Radio button of the "Test set destination" choice of the Generate synthetic documents form.',
  },
  testSetsLoadFailed: {
    id: 'testStudio.generateSyntheticForm.testSetsLoadFailed',
    defaultMessage: 'Could not load existing test sets. You can still create a new one; retry by reopening this form.',
    description: 'Warning under the destination choice of the Generate synthetic documents form when the list of test sets failed to load.',
  },
  nameTaken: {
    id: 'testStudio.generateSyntheticForm.nameTaken',
    defaultMessage: 'A test set with this name already exists. Choose a different name, or use "Add to existing".',
    description:
      'Error under the new test set name of the Generate synthetic documents form when a set with that name exists. "Add to existing" refers to the "Add to existing test set" radio button.',
  },
  nameRules: {
    id: 'testStudio.generateSyntheticForm.nameRules',
    defaultMessage: 'Letters, numbers, spaces, hyphens, and underscores only (max 50 chars)',
    description:
      'Error under the new test set name of the Generate synthetic documents form when the name breaks the naming rules. Letters means unaccented letters a to z only.',
  },
  newNamePlaceholder: {
    id: 'testStudio.generateSyntheticForm.newNamePlaceholder',
    defaultMessage: 'New test set name (e.g. W2 Synthetic)',
    description: 'Placeholder of the new test set name field of the Generate synthetic documents form. W2 is a US tax form; keep it.',
  },
  existingPlaceholder: {
    id: 'testStudio.generateSyntheticForm.existingPlaceholder',
    defaultMessage: 'Select a test set',
    description: 'Placeholder of the existing test set drop-down of the Generate synthetic documents form.',
  },
  existingEmpty: {
    id: 'testStudio.generateSyntheticForm.existingEmpty',
    defaultMessage: 'No completed test sets',
    description: 'Text of the open existing test set drop-down of the Generate synthetic documents form when no set is completed.',
  },
  existingLoading: {
    id: 'testStudio.generateSyntheticForm.existingLoading',
    defaultMessage: 'Loading test sets',
    description: 'Text of the open existing test set drop-down of the Generate synthetic documents form while the sets load.',
  },
  countLabel: {
    id: 'testStudio.generateSyntheticForm.countLabel',
    defaultMessage: 'Number of documents',
    description: 'Label of the field of the Generate synthetic documents form that sets how many documents to generate.',
  },
  countDescription: {
    id: 'testStudio.generateSyntheticForm.countDescription',
    defaultMessage: 'Between {min, number} and {max, number}.',
    description:
      'Help under the "Number of documents" field of the Generate synthetic documents form. {min} and {max} are the limits (1 and 50).',
  },
  countError: {
    id: 'testStudio.generateSyntheticForm.countError',
    defaultMessage: 'Enter a whole number from {min, number} to {max, number}',
    description:
      'Error under the "Number of documents" field of the Generate synthetic documents form. {min} and {max} are the limits (1 and 50).',
  },
  qualityLabel: {
    id: 'testStudio.generateSyntheticForm.qualityLabel',
    defaultMessage: 'Quality',
    description: 'Label of the quality control (faster or higher quality) of the Generate synthetic documents form.',
  },
  qualityDescription: {
    id: 'testStudio.generateSyntheticForm.qualityDescription',
    defaultMessage: 'Higher quality runs more generation/critique passes — slower and more expensive.',
    description: 'Help under the Quality control of the Generate synthetic documents form.',
  },
  augmentLabel: {
    id: 'testStudio.generateSyntheticForm.augmentLabel',
    defaultMessage: 'Image augmentation',
    description: 'Label of the option of the Generate synthetic documents form that ages the documents with scan and fax artifacts.',
  },
  augmentDescription: {
    id: 'testStudio.generateSyntheticForm.augmentDescription',
    defaultMessage:
      'Ages documents with scan/fax/photocopy artifacts (noise, skew, ink bleed) to test how your pipeline handles low-quality inputs. Leave off for clean, digital-native documents; adds time and cost.',
    description: 'Help under the "Image augmentation" option of the Generate synthetic documents form.',
  },
  augmentCheckbox: {
    id: 'testStudio.generateSyntheticForm.augmentCheckbox',
    defaultMessage: 'Apply scan/fax-style effects',
    description: 'Check box of the "Image augmentation" option of the Generate synthetic documents form.',
  },
  costNote: {
    id: 'testStudio.generateSyntheticForm.costNote',
    defaultMessage: 'Generation uses Amazon Bedrock and incurs cost proportional to the document count and quality.',
    description: 'Note at the bottom of the Generate synthetic documents form while no estimate is known. Keep Amazon Bedrock as it is.',
  },
  costNoteWithEstimate: {
    id: 'testStudio.generateSyntheticForm.costNoteWithEstimate',
    defaultMessage: 'Generation uses Amazon Bedrock and incurs cost proportional to the document count and quality. Estimated {estimate}.',
    description:
      'Note at the bottom of the Generate synthetic documents form once the generator estimated the job. {estimate} is the cost and time, for example "US$2–US$4 · ~3–6 min". Keep Amazon Bedrock as it is.',
  },
  generationFailed: {
    id: 'testStudio.generateSyntheticForm.generationFailed',
    defaultMessage: 'Generation failed',
    description: 'Heading of the error at the bottom of the Generate synthetic documents form when starting the generation job failed.',
  },
});

const NAME_RE = /^[a-zA-Z0-9\s_-]+$/;
export const toTestSetId = (name: string): string => name.replace(/ /g, '-').toLowerCase();

export const MIN_COUNT = 1;
export const MAX_COUNT = 50;
export const FAST_THRESHOLD = 7;
export const QUALITY_THRESHOLD = 9;

// Document-class names from a fetched configuration profile. Configs arrive as AWSJSON
// strings; classes live under `.classes[]`, identified by `$id` /
// `x-aws-idp-document-type` as on the backend. A version's own classes win, and
// the default config is consulted only when the version defines none: otherwise
// default classes leak into a version that deliberately scopes down to a subset.
const _parse = (v: unknown): Record<string, unknown> => {
  if (typeof v === 'string' && v) {
    try {
      return JSON.parse(v) as Record<string, unknown>;
    } catch {
      return {};
    }
  }
  return (v as Record<string, unknown>) || {};
};

const _classNamesOf = (cfg: Record<string, unknown>): string[] => {
  const classes = (cfg.classes as Array<Record<string, unknown>> | undefined) || [];
  const names: string[] = [];
  for (const c of classes) {
    const id = (c['x-aws-idp-document-type'] || c.$id || c.title || c.name) as string | undefined;
    if (id) names.push(id);
  }
  return names;
};

const extractClassNames = (custom: unknown, def: unknown): string[] => {
  const customNames = _classNamesOf(_parse(custom));
  const names = customNames.length > 0 ? customNames : _classNamesOf(_parse(def));
  return Array.from(new Set(names)).sort();
};

const mins = (n: number): number => (Number.isFinite(n) ? Math.max(1, Math.ceil(n)) : 1);

export interface GenerateFormOptions {
  /** Only load data and estimate while the form is on screen. */
  active: boolean;
  initialMode?: 'prompt' | 'config';
  initialVersion?: string;
  initialClassName?: string;
  /**
   * Open on "Add to existing test set" with this set chosen, for callers that
   * already stand on a set (its detail page). Reset returns here too.
   */
  initialDestination?: { testSetId: string; label: string };
}

export interface GenerateFormApi {
  /** The form fields, ready to drop into a Modal body or a Wizard step. */
  fields: React.JSX.Element;
  /** Summary rows for a review step (label/value pairs). */
  summary: { label: string; value: string }[];
  /** True when every required field is valid. */
  canSubmit: boolean;
  /** In-flight state from the generator hook. */
  submitting: boolean;
  /** Human-readable cost/time estimate, or null before it resolves. */
  estimateText: string | null;
  estimate: CostEstimate | null;
  error: string;
  /**
   * Start the job. Resolves with the job id, a display label and the resolved
   * destination test-set id, or null when the request failed — in which case the
   * reason is on `error`.
   */
  submit: () => Promise<{ jobId: string; label: string; testSetId: string } | null>;
  reset: () => void;
}

export const useGenerateSyntheticForm = ({
  active,
  initialMode,
  initialVersion,
  initialClassName,
  initialDestination,
}: GenerateFormOptions): GenerateFormApi => {
  const initialDestinationOption: SelectProps.Option | null = initialDestination
    ? { value: initialDestination.testSetId, label: initialDestination.label }
    : null;
  const { submitting, generateFromPrompt, generateFromConfig, suggestScenario, getEstimate } = useSyntheticDataGenerator();
  const { versions, fetchVersion } = useConfigurationVersions();
  const intl = useIntl();
  const { formatNumber, formatUsDollars } = useFormatters();
  // A whole-dollar estimate, never below US$1.
  const usd = (n: number): string => (Number.isFinite(n) ? formatUsDollars(Math.max(1, Math.round(n)), { fractionDigits: 0 }) : '—');

  const [mode, setMode] = useState<'prompt' | 'config'>('prompt');
  const [prompt, setPrompt] = useState('');
  // Prompt mode has no version to derive classes from, so its class is free text;
  // config mode selects from the chosen version's classes.
  const [promptClassName, setPromptClassName] = useState('');
  const [count, setCount] = useState('5');
  const [augment, setAugment] = useState(false);
  const [threshold, setThreshold] = useState(FAST_THRESHOLD);
  const [scenario, setScenario] = useState('');
  const [suggesting, setSuggesting] = useState(false);
  const [scenarioSuggestions, setScenarioSuggestions] = useState<string[]>([]);
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<SelectProps.Option | null>(null);
  const [selectedClass, setSelectedClass] = useState<SelectProps.Option | null>(null);
  const [classOptions, setClassOptions] = useState<SelectProps.Option[]>([]);
  const [classesLoading, setClassesLoading] = useState(false);
  // What failed, kept as data and worded while the form renders, so it follows the language.
  const [failure, setFailure] = useState<unknown>(null);
  const error = failure === null ? '' : getErrorMessage(failure, intl);

  // Destination: create a new test set (by name) or append to an existing one.
  const [destMode, setDestMode] = useState<'new' | 'existing'>(initialDestinationOption ? 'existing' : 'new');
  const [newTestSetName, setNewTestSetName] = useState('');
  const [existingTestSet, setExistingTestSet] = useState<SelectProps.Option | null>(initialDestinationOption);
  const [testSetOptions, setTestSetOptions] = useState<SelectProps.Option[]>([]);
  const [allTestSetIds, setAllTestSetIds] = useState<Set<string>>(new Set());
  const [testSetsLoading, setTestSetsLoading] = useState(false);
  const [testSetsError, setTestSetsError] = useState(false);

  const versionOptions = useMemo<SelectProps.Option[]>(
    () => versions.map((v) => ({ label: v.versionName, value: v.versionName })),
    [versions],
  );

  // Seed initial values when opened from a deep-link.
  useEffect(() => {
    if (!active) return;
    if (initialMode) setMode(initialMode);
    if (initialVersion) setSelectedVersion({ label: initialVersion, value: initialVersion });
    // initialClassName is applied once the version's classes load (below).
  }, [active, initialMode, initialVersion]);

  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    setTestSetsLoading(true);
    setTestSetsError(false);
    client
      .graphql({ query: getTestSets })
      .then((result) => {
        if (cancelled) return;
        const all = (result.data.getTestSets || []).filter((t): t is NonNullable<typeof t> => t != null);
        setAllTestSetIds(new Set(all.map((t) => t.id)));
        setTestSetOptions(all.filter((t) => t.status === 'COMPLETED').map((t) => ({ label: t.name, value: t.id })));
      })
      .catch(() => {
        if (!cancelled) {
          setTestSetOptions([]);
          setAllTestSetIds(new Set());
          setTestSetsError(true);
        }
      })
      .finally(() => {
        if (!cancelled) setTestSetsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [active]);

  // Depends on the version name string only: fetchVersion is not memoized, so
  // listing it here would re-fire this effect every render (an infinite
  // getConfigVersion loop).
  const versionName = selectedVersion?.value;
  useEffect(() => {
    if (!versionName) {
      setClassOptions([]);
      setSelectedClass(null);
      return;
    }
    let cancelled = false;
    setClassesLoading(true);
    setSelectedClass(null);
    fetchVersion(versionName)
      .then((cfg) => {
        if (cancelled) return;
        const names = extractClassNames(cfg.custom, cfg.default);
        setClassOptions(names.map((n) => ({ label: n, value: n })));
        if (initialClassName && names.includes(initialClassName)) {
          setSelectedClass({ label: initialClassName, value: initialClassName });
        }
      })
      .finally(() => {
        if (!cancelled) setClassesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [versionName]);

  const parsedCount = Number(count);
  const countValid = Number.isInteger(parsedCount) && parsedCount >= MIN_COUNT && parsedCount <= MAX_COUNT;

  // Live cost/time estimate, refreshed when count or quality change.
  useEffect(() => {
    if (!active || !countValid) {
      setEstimate(null);
      return;
    }
    let cancelled = false;
    getEstimate(parsedCount, threshold)
      .then((e) => {
        if (!cancelled) setEstimate(e);
      })
      .catch(() => {
        if (!cancelled) setEstimate(null);
      });
    return () => {
      cancelled = true;
    };
  }, [active, parsedCount, threshold, countValid]);

  const trimmedNewName = newTestSetName.trim();
  const nameFormatValid = trimmedNewName.length > 0 && trimmedNewName.length <= 50 && NAME_RE.test(trimmedNewName);
  // A new name whose derived id matches an existing set would silently append to
  // that set, so it is rejected instead.
  const newNameCollides = nameFormatValid && allTestSetIds.has(toTestSetId(trimmedNewName));
  const newNameValid = nameFormatValid && !newNameCollides;
  const destValid = destMode === 'new' ? newNameValid : Boolean(existingTestSet);
  const canSubmit =
    countValid && destValid && (mode === 'prompt' ? prompt.trim().length > 0 : Boolean(selectedVersion) && Boolean(selectedClass));

  const reset = () => {
    setMode('prompt');
    setPrompt('');
    setPromptClassName('');
    setCount('5');
    setAugment(false);
    setThreshold(FAST_THRESHOLD);
    setScenario('');
    setScenarioSuggestions([]);
    setEstimate(null);
    setSelectedVersion(null);
    setSelectedClass(null);
    setClassOptions([]);
    setDestMode(initialDestinationOption ? 'existing' : 'new');
    setNewTestSetName('');
    setExistingTestSet(initialDestinationOption);
    setFailure(null);
  };

  const handleSuggestScenario = async () => {
    setSuggesting(true);
    setScenarioSuggestions([]);
    try {
      const suggestions = await suggestScenario({
        className: mode === 'config' ? (selectedClass?.value as string) : promptClassName.trim() || undefined,
        versionName: mode === 'config' ? (selectedVersion?.value as string) : undefined,
        prompt: mode === 'prompt' ? prompt.trim() || undefined : undefined,
      });
      setScenarioSuggestions(suggestions);
      if (suggestions.length > 0 && !scenario.trim()) {
        setScenario(suggestions[0]);
      }
    } finally {
      setSuggesting(false);
    }
  };

  const submit = async (): Promise<{ jobId: string; label: string; testSetId: string } | null> => {
    setFailure(null);
    const dest = destMode === 'new' ? { testSetName: trimmedNewName } : { testSetId: existingTestSet?.value as string };
    const resolvedId = destMode === 'new' ? toTestSetId(trimmedNewName) : (existingTestSet?.value as string);
    const label = destMode === 'new' ? trimmedNewName : (existingTestSet?.label as string) || resolvedId;
    try {
      const jobId =
        mode === 'prompt'
          ? await generateFromPrompt({
              prompt: prompt.trim(),
              count: parsedCount,
              className: promptClassName.trim() || undefined,
              augment,
              threshold,
              scenario: scenario.trim() || undefined,
              ...dest,
            })
          : await generateFromConfig({
              configVersion: selectedVersion?.value as string,
              className: selectedClass?.value as string,
              count: parsedCount,
              augment,
              threshold,
              scenario: scenario.trim() || undefined,
              ...dest,
            });
      reset();
      return { jobId, label, testSetId: resolvedId };
    } catch (err) {
      setFailure(err);
      return null;
    }
  };

  const estimateText = estimate
    ? intl.formatMessage(messages.estimate, {
        costLow: usd(estimate.estimated_usd_low),
        costHigh: usd(estimate.estimated_usd_high),
        minutesLow: mins(estimate.estimated_minutes_low),
        minutesHigh: mins(estimate.estimated_minutes_high),
      })
    : null;

  const summary: { label: string; value: string }[] = [
    {
      label: intl.formatMessage(messages.summarySource),
      value: intl.formatMessage(mode === 'prompt' ? messages.modePrompt : messages.modeConfig),
    },
    ...(mode === 'prompt'
      ? [{ label: intl.formatMessage(messages.summaryDescription), value: prompt.trim() || '—' }]
      : [
          { label: intl.formatMessage(messages.summaryProfile), value: (selectedVersion?.label as string) || '—' },
          { label: intl.formatMessage(messages.summaryClass), value: (selectedClass?.label as string) || '—' },
        ]),
    {
      label: intl.formatMessage(messages.summaryDestination),
      value:
        destMode === 'new'
          ? intl.formatMessage(messages.destinationNew, { name: trimmedNewName || '—' })
          : intl.formatMessage(messages.destinationExisting, { name: existingTestSet?.label ?? '—' }),
    },
    { label: intl.formatMessage(messages.summaryDocuments), value: countValid ? formatNumber(parsedCount) : '—' },
    {
      label: intl.formatMessage(messages.summaryQuality),
      value: intl.formatMessage(threshold === QUALITY_THRESHOLD ? messages.qualityHigher : messages.qualityFaster),
    },
    {
      label: intl.formatMessage(messages.summaryAugment),
      value: intl.formatMessage(augment ? messages.augmentOn : messages.augmentOff),
    },
    { label: intl.formatMessage(messages.summaryEstimate), value: estimateText ?? intl.formatMessage(messages.calculating) },
  ];

  const fields = (
    <SpaceBetween size="m">
      {/* Tiles, not Tabs: mutually exclusive modes read as a decision, and this
          matches the wizard's source step. */}
      <FormField label={intl.formatMessage(messages.modeQuestion)} stretch>
        <Tiles
          value={mode}
          onChange={({ detail }) => setMode(detail.value as 'prompt' | 'config')}
          items={[
            {
              value: 'prompt',
              label: intl.formatMessage(messages.modePrompt),
              description: intl.formatMessage(messages.modePromptDescription),
            },
            {
              value: 'config',
              label: intl.formatMessage(messages.modeConfig),
              description: intl.formatMessage(messages.modeConfigDescription),
            },
          ]}
        />
      </FormField>

      {mode === 'prompt' ? (
        <>
          <FormField label={intl.formatMessage(messages.promptLabel)} description={intl.formatMessage(messages.promptDescription)}>
            <Textarea
              value={prompt}
              onChange={({ detail }) => setPrompt(detail.value)}
              placeholder={intl.formatMessage(messages.promptPlaceholder)}
              rows={3}
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.promptClassLabel)}
            description={intl.formatMessage(messages.promptClassDescription)}
          >
            <Input
              value={promptClassName}
              onChange={({ detail }) => setPromptClassName(detail.value)}
              placeholder={intl.formatMessage(messages.promptClassPlaceholder)}
            />
          </FormField>
        </>
      ) : (
        <>
          <FormField label={intl.formatMessage(messages.profileLabel)} description={intl.formatMessage(messages.profileDescription)}>
            <Select
              selectedOption={selectedVersion}
              onChange={({ detail }) => setSelectedVersion(detail.selectedOption)}
              options={versionOptions}
              placeholder={intl.formatMessage(messages.profilePlaceholder)}
              filteringType="auto"
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.classLabel)} description={intl.formatMessage(messages.classDescription)}>
            <Select
              selectedOption={selectedClass}
              onChange={({ detail }) => setSelectedClass(detail.selectedOption)}
              options={classOptions}
              placeholder={intl.formatMessage(selectedVersion ? messages.classPlaceholder : messages.classPlaceholderNoProfile)}
              disabled={!selectedVersion}
              empty={intl.formatMessage(messages.classEmpty)}
              statusType={classesLoading ? 'loading' : 'finished'}
              loadingText={intl.formatMessage(messages.classLoading)}
              filteringType="auto"
            />
          </FormField>
        </>
      )}

      <FormField
        label={intl.formatMessage(messages.scenarioLabel)}
        description={intl.formatMessage(messages.scenarioDescription)}
        secondaryControl={
          <Button iconName="gen-ai" loading={suggesting} onClick={handleSuggestScenario}>
            <FormattedMessage {...messages.suggest} />
          </Button>
        }
      >
        <Textarea
          value={scenario}
          onChange={({ detail }) => setScenario(detail.value)}
          placeholder={intl.formatMessage(messages.scenarioPlaceholder)}
          rows={2}
        />
      </FormField>
      {scenarioSuggestions.length > 1 && (
        <SpaceBetween size="xs">
          <Box variant="small" color="text-body-secondary">
            <FormattedMessage {...messages.suggestions} />
          </Box>
          <SpaceBetween size="xxs">
            {scenarioSuggestions.map((s) => (
              <Button key={s} variant="inline-link" onClick={() => setScenario(s)}>
                {s}
              </Button>
            ))}
          </SpaceBetween>
        </SpaceBetween>
      )}

      <FormField label={intl.formatMessage(messages.destinationLabel)} description={intl.formatMessage(messages.destinationDescription)}>
        <SpaceBetween size="xs">
          <RadioGroup
            value={destMode}
            onChange={({ detail }) => setDestMode(detail.value as 'new' | 'existing')}
            items={[
              { value: 'new', label: intl.formatMessage(messages.destinationNewOption) },
              {
                value: 'existing',
                label: intl.formatMessage(messages.destinationExistingOption),
                disabled: testSetsLoading || testSetOptions.length === 0,
              },
            ]}
          />
          {testSetsError && (
            <Alert type="warning">
              <FormattedMessage {...messages.testSetsLoadFailed} />
            </Alert>
          )}
          {destMode === 'new' ? (
            <FormField
              errorText={
                newTestSetName && newNameCollides
                  ? intl.formatMessage(messages.nameTaken)
                  : newTestSetName && !nameFormatValid
                    ? intl.formatMessage(messages.nameRules)
                    : undefined
              }
            >
              <Input
                value={newTestSetName}
                onChange={({ detail }) => setNewTestSetName(detail.value)}
                placeholder={intl.formatMessage(messages.newNamePlaceholder)}
              />
            </FormField>
          ) : (
            <Select
              selectedOption={existingTestSet}
              onChange={({ detail }) => setExistingTestSet(detail.selectedOption)}
              options={testSetOptions}
              placeholder={intl.formatMessage(messages.existingPlaceholder)}
              empty={intl.formatMessage(messages.existingEmpty)}
              statusType={testSetsLoading ? 'loading' : 'finished'}
              loadingText={intl.formatMessage(messages.existingLoading)}
              filteringType="auto"
            />
          )}
        </SpaceBetween>
      </FormField>

      <FormField
        label={intl.formatMessage(messages.countLabel)}
        description={intl.formatMessage(messages.countDescription, { min: MIN_COUNT, max: MAX_COUNT })}
        errorText={count !== '' && !countValid ? intl.formatMessage(messages.countError, { min: MIN_COUNT, max: MAX_COUNT }) : undefined}
      >
        <Input type="number" value={count} onChange={({ detail }) => setCount(detail.value)} />
      </FormField>

      <FormField label={intl.formatMessage(messages.qualityLabel)} description={intl.formatMessage(messages.qualityDescription)}>
        <SegmentedControl
          selectedId={String(threshold)}
          onChange={({ detail }) => setThreshold(Number(detail.selectedId))}
          options={[
            { id: String(FAST_THRESHOLD), text: intl.formatMessage(messages.qualityFaster) },
            { id: String(QUALITY_THRESHOLD), text: intl.formatMessage(messages.qualityHigher) },
          ]}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.augmentLabel)} description={intl.formatMessage(messages.augmentDescription)}>
        <Checkbox checked={augment} onChange={({ detail }) => setAugment(detail.checked)}>
          <FormattedMessage {...messages.augmentCheckbox} />
        </Checkbox>
      </FormField>

      <Alert type="info">
        {estimateText ? (
          <FormattedMessage {...messages.costNoteWithEstimate} values={{ estimate: estimateText }} />
        ) : (
          <FormattedMessage {...messages.costNote} />
        )}
      </Alert>

      {error && (
        <Alert type="error" header={intl.formatMessage(messages.generationFailed)}>
          {error}
        </Alert>
      )}
    </SpaceBetween>
  );

  return { fields, summary, canSubmit, submitting, estimateText, estimate, error, submit, reset };
};

export default useGenerateSyntheticForm;
