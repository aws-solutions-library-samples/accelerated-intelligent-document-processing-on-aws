// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Shared option lists and validators for test-set creation, so every entry point
 * validates identically. The rules mirror validate_test_set_name /
 * validate_description in
 * nested/api-resolvers/src/lambda/test_set_resolver/index.py and must be kept in
 * step with them.
 *
 * The option labels are message descriptors, turned into text when a screen renders
 * them (`bucketOptions(intl)`, `timeFilterOptions(intl)`, ...); the values are what
 * the API takes and stay as they are.
 */

import type { SelectProps } from '@cloudscape-design/components';
import { defineMessages, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{
  bucketInput: NoMessageValues;
  bucketTestSet: NoMessageValues;
  timeNoFilter: NoMessageValues;
  timeLastHour: NoMessageValues;
  timeLast4Hours: NoMessageValues;
  timeLast24Hours: NoMessageValues;
  timeLast7Days: NoMessageValues;
  timeLast30Days: NoMessageValues;
  timeCustom: NoMessageValues;
  classTypeUnspecified: NoMessageValues;
  classTypeSingleClass: NoMessageValues;
  classTypeMultiClass: NoMessageValues;
  classTypePacketSplitting: NoMessageValues;
  sourceUploadLabeledLabel: NoMessageValues;
  sourceUploadLabeledDescription: NoMessageValues;
  sourceUploadLabeledOutcome: NoMessageValues;
  sourceUploadDocumentsLabel: NoMessageValues;
  sourceUploadDocumentsDescription: NoMessageValues;
  sourceUploadDocumentsOutcome: NoMessageValues;
  sourceExistingFilesLabel: NoMessageValues;
  sourceExistingFilesDescription: NoMessageValues;
  sourceExistingFilesOutcome: NoMessageValues;
  sourceGenerateLabel: NoMessageValues;
  sourceGenerateDescription: NoMessageValues;
  sourceGenerateOutcome: NoMessageValues;
  sourceEmptyLabel: NoMessageValues;
  sourceEmptyDescription: NoMessageValues;
  sourceEmptyOutcome: NoMessageValues;
}>({
  bucketInput: {
    id: 'testStudio.testSetOptions.bucketInput',
    defaultMessage: 'Input Bucket',
    description:
      'Option of the Bucket drop-down when picking files for a test set by file pattern: the bucket documents are uploaded to for processing.',
  },
  bucketTestSet: {
    id: 'testStudio.testSetOptions.bucketTestSet',
    defaultMessage: 'Test Set Bucket',
    description: 'Option of the Bucket drop-down when picking files for a test set by file pattern: the bucket that holds test set files.',
  },
  timeNoFilter: {
    id: 'testStudio.testSetOptions.timeNoFilter',
    defaultMessage: 'No filter',
    description: 'Option of the "Modified after" drop-down when picking files for a test set by file pattern: files of any age match.',
  },
  timeLastHour: {
    id: 'testStudio.testSetOptions.timeLastHour',
    defaultMessage: 'Last 1 hour',
    description: 'Option of the "Modified after" drop-down when picking files for a test set: only files modified in the last hour match.',
  },
  timeLast4Hours: {
    id: 'testStudio.testSetOptions.timeLast4Hours',
    defaultMessage: 'Last 4 hours',
    description:
      'Option of the "Modified after" drop-down when picking files for a test set: only files modified in the last 4 hours match.',
  },
  timeLast24Hours: {
    id: 'testStudio.testSetOptions.timeLast24Hours',
    defaultMessage: 'Last 24 hours',
    description:
      'Option of the "Modified after" drop-down when picking files for a test set: only files modified in the last 24 hours match.',
  },
  timeLast7Days: {
    id: 'testStudio.testSetOptions.timeLast7Days',
    defaultMessage: 'Last 7 days',
    description:
      'Option of the "Modified after" drop-down when picking files for a test set: only files modified in the last 7 days match.',
  },
  timeLast30Days: {
    id: 'testStudio.testSetOptions.timeLast30Days',
    defaultMessage: 'Last 30 days',
    description:
      'Option of the "Modified after" drop-down when picking files for a test set: only files modified in the last 30 days match.',
  },
  timeCustom: {
    id: 'testStudio.testSetOptions.timeCustom',
    defaultMessage: 'Custom date/time',
    description:
      'Option of the "Modified after" drop-down when picking files for a test set: shows a date and a time field to enter the cutoff.',
  },
  classTypeUnspecified: {
    id: 'testStudio.testSetOptions.classTypeUnspecified',
    defaultMessage: 'Unspecified',
    description:
      'Option of the "Document classification type" drop-down of a test set, and its value on review: no type is recorded for the set.',
  },
  classTypeSingleClass: {
    id: 'testStudio.testSetOptions.classTypeSingleClass',
    defaultMessage: 'Single Class',
    description:
      'Document classification type of a test set: every document is of one document class. A drop-down option and a short badge in the Test Sets table.',
  },
  classTypeMultiClass: {
    id: 'testStudio.testSetOptions.classTypeMultiClass',
    defaultMessage: 'Multi Class',
    description:
      'Document classification type of a test set: the documents are of several document classes. A drop-down option and a short badge in the Test Sets table.',
  },
  classTypePacketSplitting: {
    id: 'testStudio.testSetOptions.classTypePacketSplitting',
    defaultMessage: 'Packet Splitting',
    description:
      'Document classification type of a test set: each file is a packet of several documents to split apart. A drop-down option and a short badge in the Test Sets table.',
  },
  sourceUploadLabeledLabel: {
    id: 'testStudio.testSetOptions.sourceUploadLabeledLabel',
    defaultMessage: 'Upload documents with ground truth',
    description: 'Title of a source tile on the first step of the Create test set wizard: upload a zip of documents and their labels.',
  },
  sourceUploadLabeledDescription: {
    id: 'testStudio.testSetOptions.sourceUploadLabeledDescription',
    defaultMessage: 'A zip containing input/ and baseline/ folders. Use this when you already have verified labels.',
    description:
      'Description of the "Upload documents with ground truth" source tile of the Create test set wizard. Keep the folder names input/ and baseline/ as they are.',
  },
  sourceUploadLabeledOutcome: {
    id: 'testStudio.testSetOptions.sourceUploadLabeledOutcome',
    defaultMessage: 'Ready to publish',
    description:
      'What the user has once the wizard finishes with the "Upload documents with ground truth" source: shown after an arrow on the source tile and as the "You will have" value on the review step.',
  },
  sourceUploadDocumentsLabel: {
    id: 'testStudio.testSetOptions.sourceUploadDocumentsLabel',
    defaultMessage: 'Upload documents only',
    description: 'Title of a source tile on the first step of the Create test set wizard: upload a zip of documents with no labels.',
  },
  sourceUploadDocumentsDescription: {
    id: 'testStudio.testSetOptions.sourceUploadDocumentsDescription',
    defaultMessage: 'A zip of documents with no labels. Generate draft labels afterwards and review the least confident.',
    description: 'Description of the "Upload documents only" source tile of the Create test set wizard.',
  },
  sourceUploadDocumentsOutcome: {
    id: 'testStudio.testSetOptions.sourceUploadDocumentsOutcome',
    defaultMessage: 'Needs labeling',
    description:
      'What the user has once the wizard finishes with the "Upload documents only" source: shown after an arrow on the source tile and as the "You will have" value on the review step.',
  },
  sourceExistingFilesLabel: {
    id: 'testStudio.testSetOptions.sourceExistingFilesLabel',
    defaultMessage: 'From files in S3',
    description:
      'Title of a source tile on the first step of the Create test set wizard: pick files already in an S3 bucket by file pattern. Keep S3 as it is.',
  },
  sourceExistingFilesDescription: {
    id: 'testStudio.testSetOptions.sourceExistingFilesDescription',
    defaultMessage:
      'Match documents already in the input bucket (files you have already processed) or files you have uploaded to the test set bucket, by file pattern.',
    description: 'Description of the "From files in S3" source tile of the Create test set wizard.',
  },
  sourceExistingFilesOutcome: {
    id: 'testStudio.testSetOptions.sourceExistingFilesOutcome',
    defaultMessage: 'Labeled where baselines exist',
    description:
      'What the user has once the wizard finishes with the "From files in S3" source (documents with ground truth are labeled, the others are not): shown after an arrow on the source tile and as the "You will have" value on the review step.',
  },
  sourceGenerateLabel: {
    id: 'testStudio.testSetOptions.sourceGenerateLabel',
    defaultMessage: 'Generate synthetic documents',
    description:
      'Title of a source tile on the first step of the Create test set wizard: have the Test Set Generator create documents and their labels.',
  },
  sourceGenerateDescription: {
    id: 'testStudio.testSetOptions.sourceGenerateDescription',
    defaultMessage: 'Create documents and matching ground truth from a configuration or a description.',
    description: 'Description of the "Generate synthetic documents" source tile of the Create test set wizard.',
  },
  sourceGenerateOutcome: {
    id: 'testStudio.testSetOptions.sourceGenerateOutcome',
    defaultMessage: 'Synthetic, labeled',
    description:
      'What the user has once the wizard finishes with the "Generate synthetic documents" source (generated documents that come with labels): shown after an arrow on the source tile.',
  },
  sourceEmptyLabel: {
    id: 'testStudio.testSetOptions.sourceEmptyLabel',
    defaultMessage: 'Start empty',
    description: 'Title of a source tile on the first step of the Create test set wizard: create a test set with no documents.',
  },
  sourceEmptyDescription: {
    id: 'testStudio.testSetOptions.sourceEmptyDescription',
    defaultMessage:
      'Create the set now and add documents later from its page: processed documents, files in a bucket, a zip, or generated documents.',
    description: 'Description of the "Start empty" source tile of the Create test set wizard.',
  },
  sourceEmptyOutcome: {
    id: 'testStudio.testSetOptions.sourceEmptyOutcome',
    defaultMessage: 'Empty',
    description:
      'What the user has once the wizard finishes with the "Start empty" source (a test set with no documents): shown after an arrow on the source tile and as the "You will have" value on the review step.',
  },
});

/** An option of a drop-down: the value the API takes and the descriptor of its label. */
interface OptionChoice {
  value: string;
  label: MessageDescriptor;
}

const BUCKET_CHOICES: OptionChoice[] = [
  { value: 'input', label: messages.bucketInput },
  { value: 'testset', label: messages.bucketTestSet },
];

const TIME_FILTER_CHOICES: OptionChoice[] = [
  { value: '', label: messages.timeNoFilter },
  { value: '1', label: messages.timeLastHour },
  { value: '4', label: messages.timeLast4Hours },
  { value: '24', label: messages.timeLast24Hours },
  { value: '168', label: messages.timeLast7Days },
  { value: '720', label: messages.timeLast30Days },
  { value: 'custom', label: messages.timeCustom },
];

const DOCUMENT_CLASS_TYPE_CHOICES: OptionChoice[] = [
  { value: '', label: messages.classTypeUnspecified },
  { value: 'SINGLE_CLASS', label: messages.classTypeSingleClass },
  { value: 'MULTI_CLASS', label: messages.classTypeMultiClass },
  { value: 'PACKET_SPLITTING', label: messages.classTypePacketSplitting },
];

const toOptions = (intl: IntlShape, choices: OptionChoice[]): SelectProps.Option[] =>
  choices.map((choice) => ({ label: intl.formatMessage(choice.label), value: choice.value }));

/** The Bucket drop-down's options, labeled in the UI's language. */
export const bucketOptions = (intl: IntlShape): SelectProps.Option[] => toOptions(intl, BUCKET_CHOICES);

/** The "Modified after" drop-down's options, labeled in the UI's language; the value is a number of hours, '' or 'custom'. */
export const timeFilterOptions = (intl: IntlShape): SelectProps.Option[] => toOptions(intl, TIME_FILTER_CHOICES);

/** The "Document classification type" drop-down's options, labeled in the UI's language; '' is unspecified. */
export const documentClassTypeOptions = (intl: IntlShape): SelectProps.Option[] => toOptions(intl, DOCUMENT_CLASS_TYPE_CHOICES);

/** The label of a stored document classification type; a type this list does not know is shown as stored. */
export const documentClassTypeLabel = (intl: IntlShape, value: string): string => {
  const choice = DOCUMENT_CLASS_TYPE_CHOICES.find((c) => c.value === value);
  return choice ? intl.formatMessage(choice.label) : value;
};

const englishOptions = (choices: OptionChoice[]): SelectProps.Option[] =>
  choices.map((choice) => ({ label: String(choice.label.defaultMessage), value: choice.value }));

// shortcut: English for AddDocumentsModals.tsx (PR 1) until it formats bucketOptions(intl); drop it then.
export const BUCKET_OPTIONS: SelectProps.Option[] = englishOptions(BUCKET_CHOICES);

// shortcut: English for AddDocumentsModals.tsx (PR 1) until it formats timeFilterOptions(intl); drop it then.
export const TIME_FILTER_OPTIONS: SelectProps.Option[] = englishOptions(TIME_FILTER_CHOICES);

/** Mirrors the resolver's validate_test_set_name. */
export const validateTestSetName = (name: string): boolean => /^[a-zA-Z0-9 _-]+$/.test(name) && name.length <= 50;

/** Mirrors the resolver's validate_description. */
export const validateDescription = (desc: string): boolean => desc.length <= 500;

/**
 * How a test set is created. Each source leaves the set in a materially different
 * state, so the UI names sources by outcome (labeled, needs labeling, synthetic)
 * rather than by mechanism.
 */
export type CreateSource = 'upload-labeled' | 'upload-documents' | 'existing-files' | 'generate' | 'empty';

export interface CreateSourceMeta {
  value: CreateSource;
  label: MessageDescriptor;
  description: MessageDescriptor;
  /** What you have when the wizard finishes. */
  outcome: MessageDescriptor;
}

export const CREATE_SOURCES: CreateSourceMeta[] = [
  {
    value: 'upload-labeled',
    label: messages.sourceUploadLabeledLabel,
    description: messages.sourceUploadLabeledDescription,
    outcome: messages.sourceUploadLabeledOutcome,
  },
  {
    value: 'upload-documents',
    label: messages.sourceUploadDocumentsLabel,
    description: messages.sourceUploadDocumentsDescription,
    outcome: messages.sourceUploadDocumentsOutcome,
  },
  {
    value: 'existing-files',
    label: messages.sourceExistingFilesLabel,
    description: messages.sourceExistingFilesDescription,
    outcome: messages.sourceExistingFilesOutcome,
  },
  {
    value: 'generate',
    label: messages.sourceGenerateLabel,
    description: messages.sourceGenerateDescription,
    outcome: messages.sourceGenerateOutcome,
  },
  {
    value: 'empty',
    label: messages.sourceEmptyLabel,
    description: messages.sourceEmptyDescription,
    outcome: messages.sourceEmptyOutcome,
  },
];
