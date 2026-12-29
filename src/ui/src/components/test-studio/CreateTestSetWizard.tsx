// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * CreateTestSetWizard — the single guided path for creating a test set.
 *
 * Steps are named for the outcome (what you end up with) rather than the
 * mechanism, and the source is one explicit choice. Every create/add entry point
 * routes through here so the flows cannot drift apart.
 */

import React, { useRef, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  DatePicker,
  ExpandableSection,
  FileUpload,
  FormField,
  Input,
  KeyValuePairs,
  Link,
  Modal,
  Select,
  SpaceBetween,
  StatusIndicator,
  Tiles,
  TimeInput,
  Wizard,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import useUserRole from '../../hooks/use-user-role';
import useQuickStartAvailable from '../../hooks/use-quick-start-available';
import { addTestSet, addTestSetFromUpload, createEmptyTestSet, listBucketFiles, validateTestFileName } from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { DISCOVERY_PATH } from '../../routes/constants';
import { useFormatters } from '../../i18n/format';
import useFileTokenFormatters from '../common/useFileTokenFormatters';
import useGenerateSyntheticForm from './useGenerateSyntheticForm';
import { formatLeftOut, patternPreviewMessages, splitPatternMatches } from './patternPreview';
import { createLatestResponseGuard } from './latestResponseOnly';
import { customCutoffIsInvalid, invalidCustomField, modifiedAfterMessages, resolveModifiedAfter } from './modifiedAfter';
import {
  bucketOptions,
  CREATE_SOURCES,
  documentClassTypeOptions,
  inUiLanguage,
  timeFilterOptions,
  validateDescription,
  validateTestSetName,
} from './testSetOptions';
import type { CreateSource } from './testSetOptions';

const client = generateClient();

type LinkTag = { readonly link: MessageTag };
type StrongTag = { readonly strong: MessageTag };
type Reason = { readonly reason: string };
type CreatedAs = { readonly name: string; readonly id: string };
type StepCount = { readonly stepNumber: number; readonly stepsCount: number };

const messages = defineMessages<{
  noConfigurationWithQuickStart: LinkTag;
  noConfiguration: LinkTag;
  generateWritersOnly: NoMessageValues;
  enterPatternFirst: NoMessageValues;
  noFilesMatched: NoMessageValues;
  checkFailed: Reason;
  nameTaken: { readonly id: string };
  nameCheckFailed: Reason;
  chooseZip: NoMessageValues;
  noUploadUrl: NoMessageValues;
  uploadFailed: { readonly status: number; readonly statusText: string };
  createdForLabeling: CreatedAs;
  createdFromUpload: CreatedAs;
  createdFromPattern: { readonly name: string; readonly count: number };
  createdEmpty: CreatedAs;
  nameRequired: NoMessageValues;
  nameRules: NoMessageValues;
  descriptionTooLong: NoMessageValues;
  createFailed: Reason;
  generationNeedsConfiguration: NoMessageValues;
  labelingNeedsConfiguration: NoMessageValues;
  generateConfigurationNote: NoMessageValues;
  existingFilesConfigurationNote: NoMessageValues;
  uploadDocumentsConfigurationNote: NoMessageValues;
  sourceQuestion: NoMessageValues;
  sourceTileDescription: { readonly description: string; readonly outcome: string };
  generatorNotInstalled: NoMessageValues;
  patternAdminsOnly: NoMessageValues;
  nameLabel: NoMessageValues;
  nameDescription: NoMessageValues;
  invalidName: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionTooLongShort: NoMessageValues;
  descriptionPlaceholder: NoMessageValues;
  classTypeLabel: NoMessageValues;
  classTypeDescription: NoMessageValues;
  zipFileLabel: NoMessageValues;
  zipDocumentsOnlyDescription: NoMessageValues;
  zipLabeledDescription: NoMessageValues;
  zipConstraint: NoMessageValues;
  chooseZipButton: NoMessageValues;
  dropZip: NoMessageValues;
  removeFile: { readonly fileNumber: number };
  errorIcon: NoMessageValues;
  warningIcon: NoMessageValues;
  requiredZipStructure: NoMessageValues;
  zipStructureBaselineNote: NoMessageValues;
  namePlaceholder: NoMessageValues;
  bucketLabel: NoMessageValues;
  bucketDescription: NoMessageValues;
  filePatternLabel: NoMessageValues;
  filePatternDescription: NoMessageValues;
  modifiedAfterLabel: NoMessageValues;
  modifiedAfterDescription: NoMessageValues;
  dateLabel: NoMessageValues;
  datePlaceholder: NoMessageValues;
  chooseDate: NoMessageValues;
  chooseDateSelected: { readonly date: string };
  timeLabel: NoMessageValues;
  checkMatchingFiles: NoMessageValues;
  inputBucketNote: NoMessageValues;
  generationFailed: NoMessageValues;
  backgroundJobHeader: NoMessageValues;
  backgroundJobBody: NoMessageValues;
  reviewSource: NoMessageValues;
  reviewOutcome: NoMessageValues;
  reviewName: NoMessageValues;
  reviewDescription: NoMessageValues;
  reviewClassType: NoMessageValues;
  reviewZipFile: NoMessageValues;
  reviewBucket: NoMessageValues;
  reviewPattern: NoMessageValues;
  reviewFilesToAdd: NoMessageValues;
  notChecked: NoMessageValues;
  nextStepHeader: NoMessageValues;
  emptyNextStep: StrongTag;
  uploadDocumentsNextStep: StrongTag;
  modalHeader: NoMessageValues;
  completeRequiredFields: NoMessageValues;
  enterValidName: NoMessageValues;
  chooseZipToContinue: NoMessageValues;
  enterPatternToContinue: NoMessageValues;
  stepNumber: { readonly stepNumber: number };
  collapsedSteps: StepCount;
  cancelButton: NoMessageValues;
  previousButton: NoMessageValues;
  nextButton: NoMessageValues;
  generateDocumentsButton: NoMessageValues;
  createButton: NoMessageValues;
  optional: NoMessageValues;
  stepChooseSource: NoMessageValues;
  stepConfigure: NoMessageValues;
  stepReview: NoMessageValues;
}>({
  noConfigurationWithQuickStart: {
    id: 'testStudio.createTestSetWizard.noConfigurationWithQuickStart',
    defaultMessage:
      'No configuration yet? <link>Discovery</link> infers classes and fields from example documents, or open Quick Start from the side navigation to describe them in your own words.',
    description:
      'Hint under the configuration prerequisite of the create-test-set wizard, shown to a user who is offered Quick Start. <link> wraps a link to the Discovery page.',
  },
  noConfiguration: {
    id: 'testStudio.createTestSetWizard.noConfiguration',
    defaultMessage: 'No configuration yet? <link>Discovery</link> infers classes and fields from example documents.',
    description:
      'Hint under the configuration prerequisite of the create-test-set wizard, shown to a user who is not offered Quick Start. <link> wraps a link to the Discovery page.',
  },
  generateWritersOnly: {
    id: 'testStudio.createTestSetWizard.generateWritersOnly',
    defaultMessage: 'Generating synthetic documents is available to Admins and Authors.',
    description:
      'Note under the source choices of the create-test-set wizard, shown when the Test Set Generator is installed but the user is not an Admin or Author, so the generate choice is not offered.',
  },
  enterPatternFirst: {
    id: 'testStudio.createTestSetWizard.enterPatternFirst',
    defaultMessage: 'Enter a file pattern first',
    description:
      'Error on the Configure step of the Create test set wizard ("From files in S3" source) when the user presses "Check matching files" with no file pattern.',
  },
  noFilesMatched: {
    id: 'testStudio.createTestSetWizard.noFilesMatched',
    defaultMessage: 'No files matched that pattern',
    description: 'Error on the Configure step of the Create test set wizard when "Check matching files" found no file for the pattern.',
  },
  checkFailed: {
    id: 'testStudio.createTestSetWizard.checkFailed',
    defaultMessage: 'Could not check files: {reason}',
    description:
      'Error on the Configure step of the Create test set wizard when "Check matching files" failed. {reason} is the error text, usually from the server, untranslated.',
  },
  nameTaken: {
    id: 'testStudio.createTestSetWizard.nameTaken',
    defaultMessage: 'A test set with the id "{id}" already exists. Choose a different name, or delete the existing set first.',
    description:
      'Error in the Create test set wizard when the name entered gives the id of a test set that already exists. {id} is that test set id (derived from the name).',
  },
  nameCheckFailed: {
    id: 'testStudio.createTestSetWizard.nameCheckFailed',
    defaultMessage: 'Could not validate the name: {reason}',
    description:
      'Error in the Create test set wizard when the server check of the test set name failed. {reason} is the error text, usually from the server, untranslated.',
  },
  chooseZip: {
    id: 'testStudio.createTestSetWizard.chooseZip',
    defaultMessage: 'Choose a zip file',
    description: 'Error in the Create test set wizard when the user creates an upload test set with no zip file chosen.',
  },
  noUploadUrl: {
    id: 'testStudio.createTestSetWizard.noUploadUrl',
    defaultMessage: 'The server did not return an upload URL',
    description:
      'Reason shown after "Could not create the test set:" in the Create test set wizard when the server gave no address to upload the zip to.',
  },
  uploadFailed: {
    id: 'testStudio.createTestSetWizard.uploadFailed',
    defaultMessage: 'Upload failed: {status} {statusText}',
    description:
      'Reason shown after "Could not create the test set:" in the Create test set wizard when the zip upload failed. {status} is the HTTP status code (for example 403) and {statusText} the HTTP status text from the storage service (for example Forbidden), untranslated.',
  },
  createdForLabeling: {
    id: 'testStudio.createTestSetWizard.createdForLabeling',
    defaultMessage: 'Test set "{name}" created as {id}. Once the zip is processed, use "Generate draft labels" to label it.',
    description:
      'Success message on the Test Sets page after the Create test set wizard created a set from a zip of documents without labels. {name} is the name entered, {id} the test set id the server created. "Generate draft labels" is the name of a button on the test set page.',
  },
  createdFromUpload: {
    id: 'testStudio.createTestSetWizard.createdFromUpload',
    defaultMessage: 'Test set "{name}" created as {id}. The zip is being processed.',
    description:
      'Success message on the Test Sets page after the Create test set wizard created a set from a zip of documents with ground truth. {name} is the name entered, {id} the test set id the server created.',
  },
  createdFromPattern: {
    id: 'testStudio.createTestSetWizard.createdFromPattern',
    defaultMessage: 'Test set "{name}" created from {count, plural, one {# matching file} other {# matching files}}.',
    description:
      'Success message on the Test Sets page after the Create test set wizard created a set from files matching a pattern. {name} is the name entered; {count} is the number of matching files counted by the check (0 when no check was run).',
  },
  createdEmpty: {
    id: 'testStudio.createTestSetWizard.createdEmpty',
    defaultMessage: 'Test set "{name}" created as {id}, with no documents yet. Open it and use Add documents.',
    description:
      'Success message on the Test Sets page after the Create test set wizard created an empty set. {name} is the name entered, {id} the test set id the server created. "Add documents" is the name of a menu on the test set page.',
  },
  nameRequired: {
    id: 'testStudio.createTestSetWizard.nameRequired',
    defaultMessage: 'A name is required',
    description: 'Error in the Create test set wizard when the user creates a test set without a name.',
  },
  nameRules: {
    id: 'testStudio.createTestSetWizard.nameRules',
    defaultMessage: 'Name can only contain letters, numbers, spaces, hyphens and underscores (max 50 characters)',
    description:
      'Error in the Create test set wizard when the name entered breaks the naming rules. Letters means unaccented letters a to z only.',
  },
  descriptionTooLong: {
    id: 'testStudio.createTestSetWizard.descriptionTooLong',
    defaultMessage: 'Description cannot exceed 500 characters',
    description: 'Error in the Create test set wizard when the description entered is longer than 500 characters.',
  },
  createFailed: {
    id: 'testStudio.createTestSetWizard.createFailed',
    defaultMessage: 'Could not create the test set: {reason}',
    description:
      'Error on the Review step of the Create test set wizard when creating the set failed. {reason} is the error text, from the server (untranslated) or one of the upload errors of this wizard.',
  },
  generationNeedsConfiguration: {
    id: 'testStudio.createTestSetWizard.generationNeedsConfiguration',
    defaultMessage: 'Generation needs a configuration',
    description: 'Heading of a note on the Configure step of the Create test set wizard, for the "Generate synthetic documents" source.',
  },
  labelingNeedsConfiguration: {
    id: 'testStudio.createTestSetWizard.labelingNeedsConfiguration',
    defaultMessage: 'Labeling needs a configuration',
    description:
      'Heading of a note on the Configure step of the Create test set wizard, for the sources whose documents may arrive without labels.',
  },
  generateConfigurationNote: {
    id: 'testStudio.createTestSetWizard.generateConfigurationNote',
    defaultMessage:
      'Synthetic documents are generated from a configuration — the document classes and fields it defines are what gets created and labeled.',
    description: 'Body of the "Generation needs a configuration" note on the Configure step of the Create test set wizard.',
  },
  existingFilesConfigurationNote: {
    id: 'testStudio.createTestSetWizard.existingFilesConfigurationNote',
    defaultMessage:
      'Documents without an existing baseline arrive unlabeled. Generating draft labels for those needs a configuration that says what to extract: the fields you care about, per document class.',
    description:
      'Body of the "Labeling needs a configuration" note on the Configure step of the Create test set wizard, for the "From files in S3" source. A baseline is the ground truth of a document.',
  },
  uploadDocumentsConfigurationNote: {
    id: 'testStudio.createTestSetWizard.uploadDocumentsConfigurationNote',
    defaultMessage:
      'These documents arrive without ground truth. Generating draft labels for them needs a configuration that says what to extract: the fields you care about, per document class.',
    description:
      'Body of the "Labeling needs a configuration" note on the Configure step of the Create test set wizard, for the "Upload documents only" source.',
  },
  sourceQuestion: {
    id: 'testStudio.createTestSetWizard.sourceQuestion',
    defaultMessage: 'How do you want to create this test set?',
    description: 'Label above the source tiles on the first step of the Create test set wizard.',
  },
  sourceTileDescription: {
    id: 'testStudio.createTestSetWizard.sourceTileDescription',
    defaultMessage: '{description} → {outcome}',
    description:
      'Text under the title of a source tile on the first step of the Create test set wizard. {description} says what the source is, {outcome} what the user has once the wizard finishes (for example "Ready to publish"). The arrow reads "which gives".',
  },
  generatorNotInstalled: {
    id: 'testStudio.createTestSetWizard.generatorNotInstalled',
    defaultMessage: 'Synthetic generation needs the data-generator extension installed.',
    description:
      'Note under the source tiles of the Create test set wizard when the Test Set Generator extension is not installed, so the generate source is not offered.',
  },
  patternAdminsOnly: {
    id: 'testStudio.createTestSetWizard.patternAdminsOnly',
    defaultMessage: 'Importing by file pattern from a bucket is available to administrators.',
    description:
      'Note under the source tiles of the Create test set wizard for a user who is not an Admin, so the "From files in S3" source is not offered.',
  },
  nameLabel: {
    id: 'testStudio.createTestSetWizard.nameLabel',
    defaultMessage: 'Name',
    description: 'Label of the test set name field on the Configure step of the Create test set wizard.',
  },
  nameDescription: {
    id: 'testStudio.createTestSetWizard.nameDescription',
    defaultMessage: 'Letters, numbers, spaces, hyphens and underscores. Becomes the test set id.',
    description: 'Help under the Name field of the Create test set wizard. Letters means unaccented letters a to z only.',
  },
  invalidName: {
    id: 'testStudio.createTestSetWizard.invalidName',
    defaultMessage: 'Invalid name',
    description: 'Short error under the Name field of the Create test set wizard when the name breaks the naming rules.',
  },
  descriptionLabel: {
    id: 'testStudio.createTestSetWizard.descriptionLabel',
    defaultMessage: 'Description — optional',
    description: 'Label of the optional description field on the Configure step of the Create test set wizard.',
  },
  descriptionTooLongShort: {
    id: 'testStudio.createTestSetWizard.descriptionTooLongShort',
    defaultMessage: 'Too long',
    description: 'Short error under the Description field of the Create test set wizard when it is longer than 500 characters.',
  },
  descriptionPlaceholder: {
    id: 'testStudio.createTestSetWizard.descriptionPlaceholder',
    defaultMessage: 'What this set covers',
    description: 'Placeholder of the Description field of the Create test set wizard.',
  },
  classTypeLabel: {
    id: 'testStudio.createTestSetWizard.classTypeLabel',
    defaultMessage: 'Document classification type — optional',
    description:
      'Label of the optional drop-down on the Configure step of the Create test set wizard that records whether the set holds one document class, several, or packets to split.',
  },
  classTypeDescription: {
    id: 'testStudio.createTestSetWizard.classTypeDescription',
    defaultMessage: 'Metadata describing the mix of documents in this set.',
    description: 'Help under the "Document classification type" drop-down of the Create test set wizard.',
  },
  zipFileLabel: {
    id: 'testStudio.createTestSetWizard.zipFileLabel',
    defaultMessage: 'Zip file',
    description: 'Label of the zip upload field on the Configure step of the Create test set wizard.',
  },
  zipDocumentsOnlyDescription: {
    id: 'testStudio.createTestSetWizard.zipDocumentsOnlyDescription',
    defaultMessage: 'A zip with an input/ folder. No baseline/ folder is needed — you will generate draft labels next.',
    description:
      'Help under the Zip file field of the Create test set wizard for the "Upload documents only" source. Keep the folder names input/ and baseline/ as they are.',
  },
  zipLabeledDescription: {
    id: 'testStudio.createTestSetWizard.zipLabeledDescription',
    defaultMessage: 'A zip with input/ and matching baseline/ folders.',
    description:
      'Help under the Zip file field of the Create test set wizard for the "Upload documents with ground truth" source. Keep the folder names input/ and baseline/ as they are.',
  },
  zipConstraint: {
    id: 'testStudio.createTestSetWizard.zipConstraint',
    defaultMessage: 'Single .zip file',
    description: 'Constraint under the zip upload control of the Create test set wizard: one file, of type .zip.',
  },
  chooseZipButton: {
    id: 'testStudio.createTestSetWizard.chooseZipButton',
    defaultMessage: 'Choose zip file',
    description: 'Button of the zip upload control of the Create test set wizard that opens the file picker. Keep it short.',
  },
  dropZip: {
    id: 'testStudio.createTestSetWizard.dropZip',
    defaultMessage: 'Drop a zip file to upload',
    description: 'Text of the drop zone of the zip upload control of the Create test set wizard, shown while a file is dragged over it.',
  },
  removeFile: {
    id: 'testStudio.createTestSetWizard.removeFile',
    defaultMessage: 'Remove file {fileNumber}',
    description:
      'Screen-reader label of the button that removes a chosen file from the zip upload control of the Create test set wizard. {fileNumber} is its position in the list, from 1.',
  },
  errorIcon: {
    id: 'testStudio.createTestSetWizard.errorIcon',
    defaultMessage: 'Error',
    description: 'Screen-reader label of the error icon beside a file of the zip upload control of the Create test set wizard.',
  },
  warningIcon: {
    id: 'testStudio.createTestSetWizard.warningIcon',
    defaultMessage: 'Warning',
    description: 'Screen-reader label of the warning icon beside a file of the zip upload control of the Create test set wizard.',
  },
  requiredZipStructure: {
    id: 'testStudio.createTestSetWizard.requiredZipStructure',
    defaultMessage: 'Required zip structure',
    description:
      'Heading of an expandable section under the zip upload of the Create test set wizard that shows the folder tree a zip must have.',
  },
  zipStructureBaselineNote: {
    id: 'testStudio.createTestSetWizard.zipStructureBaselineNote',
    defaultMessage: '(omit for "documents only")',
    description:
      'Note on the line under baseline/ in the zip folder tree in the Create test set wizard: leave the baseline/ folder out for the "Upload documents only" source. Keep the parentheses.',
  },
  namePlaceholder: {
    id: 'testStudio.createTestSetWizard.namePlaceholder',
    defaultMessage: 'my-invoices-benchmark',
    description:
      'Placeholder of the Name field of the Create test set wizard: an example test set name. It must keep the name rules, so the translated example uses only letters a to z without accents, digits, spaces, hyphens and underscores, at most 50 characters.',
  },
  bucketLabel: {
    id: 'testStudio.createTestSetWizard.bucketLabel',
    defaultMessage: 'Bucket',
    description: 'Label of the S3 bucket drop-down on the Configure step of the Create test set wizard ("From files in S3" source).',
  },
  bucketDescription: {
    id: 'testStudio.createTestSetWizard.bucketDescription',
    defaultMessage: 'Where to look for the documents.',
    description: 'Help under the Bucket drop-down of the Create test set wizard.',
  },
  filePatternLabel: {
    id: 'testStudio.createTestSetWizard.filePatternLabel',
    defaultMessage: 'File pattern',
    description: 'Label of the file pattern field on the Configure step of the Create test set wizard ("From files in S3" source).',
  },
  filePatternDescription: {
    id: 'testStudio.createTestSetWizard.filePatternDescription',
    defaultMessage:
      '* matches within one folder, ** matches any depth, ? matches one character; the folder path before the first wildcard is exact, the rest ignores case. For example *.pdf, invoices/2024-*.pdf, or invoices/**/*.pdf',
    description:
      'Help under the File pattern field of the Create test set wizard. Keep the wildcards *, ** and ? and the example patterns exactly as they are.',
  },
  modifiedAfterLabel: {
    id: 'testStudio.createTestSetWizard.modifiedAfterLabel',
    defaultMessage: 'Modified after — optional',
    description:
      'Label of the optional time filter drop-down on the Configure step of the Create test set wizard: only files modified after a time match.',
  },
  modifiedAfterDescription: {
    id: 'testStudio.createTestSetWizard.modifiedAfterDescription',
    defaultMessage: 'Useful for picking up only recently reviewed documents.',
    description: 'Help under the "Modified after" drop-down of the Create test set wizard.',
  },
  dateLabel: {
    id: 'testStudio.createTestSetWizard.dateLabel',
    defaultMessage: 'Date',
    description: 'Label of the custom date field of the "Modified after" filter in the Create test set wizard.',
  },
  datePlaceholder: {
    id: 'testStudio.createTestSetWizard.datePlaceholder',
    defaultMessage: 'YYYY/MM/DD',
    description:
      'Placeholder of the custom date field of the "Modified after" filter in the Create test set wizard: the date format, year/month/day. Translate the letters (year, month, day), keep the order and the slashes.',
  },
  chooseDate: {
    id: 'testStudio.createTestSetWizard.chooseDate',
    defaultMessage: 'Choose date',
    description:
      'Screen-reader label of the calendar button of the custom date field in the Create test set wizard, when no date is chosen.',
  },
  chooseDateSelected: {
    id: 'testStudio.createTestSetWizard.chooseDateSelected',
    defaultMessage: 'Choose date, selected date is {date}',
    description:
      'Screen-reader label of the calendar button of the custom date field in the Create test set wizard once a date is chosen. {date} is that date as the calendar reports it.',
  },
  timeLabel: {
    id: 'testStudio.createTestSetWizard.timeLabel',
    defaultMessage: 'Time',
    description: 'Label of the custom time field of the "Modified after" filter in the Create test set wizard.',
  },
  checkMatchingFiles: {
    id: 'testStudio.createTestSetWizard.checkMatchingFiles',
    defaultMessage: 'Check matching files',
    description:
      'Button on the Configure step of the Create test set wizard that counts the files the pattern matches, before the set is created.',
  },
  inputBucketNote: {
    id: 'testStudio.createTestSetWizard.inputBucketNote',
    defaultMessage:
      'Documents without ground truth in the evaluation baseline bucket are added unlabeled, so a broad pattern brings in every file it matches. One unlabeled document makes the set read as unlabeled until it is draft-labeled.',
    description: 'Note on the Configure step of the Create test set wizard when the Input Bucket is chosen.',
  },
  generationFailed: {
    id: 'testStudio.createTestSetWizard.generationFailed',
    defaultMessage: 'Generation failed',
    description: 'Heading of the error on the Review step of the Create test set wizard when starting synthetic generation failed.',
  },
  backgroundJobHeader: {
    id: 'testStudio.createTestSetWizard.backgroundJobHeader',
    defaultMessage: 'This starts a background job',
    description: 'Heading of a note on the Review step of the Create test set wizard for the "Generate synthetic documents" source.',
  },
  backgroundJobBody: {
    id: 'testStudio.createTestSetWizard.backgroundJobBody',
    defaultMessage:
      'Generation runs on Amazon Bedrock and takes a few minutes. The test set appears in the list when it completes; you can close this and keep working.',
    description:
      'Body of the "This starts a background job" note on the Review step of the Create test set wizard. Keep Amazon Bedrock as it is.',
  },
  reviewSource: {
    id: 'testStudio.createTestSetWizard.reviewSource',
    defaultMessage: 'Source',
    description: 'Label of a value on the Review step of the Create test set wizard: the source chosen on the first step.',
  },
  reviewOutcome: {
    id: 'testStudio.createTestSetWizard.reviewOutcome',
    defaultMessage: 'You will have',
    description:
      'Label of a value on the Review step of the Create test set wizard: what the user has once the wizard finishes (for example "Ready to publish").',
  },
  reviewName: {
    id: 'testStudio.createTestSetWizard.reviewName',
    defaultMessage: 'Name',
    description: 'Label of a value on the Review step of the Create test set wizard: the test set name entered.',
  },
  reviewDescription: {
    id: 'testStudio.createTestSetWizard.reviewDescription',
    defaultMessage: 'Description',
    description: 'Label of a value on the Review step of the Create test set wizard: the description entered.',
  },
  reviewClassType: {
    id: 'testStudio.createTestSetWizard.reviewClassType',
    defaultMessage: 'Classification type',
    description: 'Label of a value on the Review step of the Create test set wizard: the document classification type chosen.',
  },
  reviewZipFile: {
    id: 'testStudio.createTestSetWizard.reviewZipFile',
    defaultMessage: 'Zip file',
    description: 'Label of a value on the Review step of the Create test set wizard: the name of the zip file chosen.',
  },
  reviewBucket: {
    id: 'testStudio.createTestSetWizard.reviewBucket',
    defaultMessage: 'Bucket',
    description: 'Label of a value on the Review step of the Create test set wizard: the S3 bucket chosen.',
  },
  reviewPattern: {
    id: 'testStudio.createTestSetWizard.reviewPattern',
    defaultMessage: 'Pattern',
    description: 'Label of a value on the Review step of the Create test set wizard: the file pattern entered.',
  },
  reviewFilesToAdd: {
    id: 'testStudio.createTestSetWizard.reviewFilesToAdd',
    defaultMessage: 'Files to add',
    description: 'Label of a value on the Review step of the Create test set wizard: the number of files the check counted.',
  },
  notChecked: {
    id: 'testStudio.createTestSetWizard.notChecked',
    defaultMessage: 'not checked',
    description:
      'Value of "Files to add" on the Review step of the Create test set wizard when the user did not run "Check matching files". Lower case in English.',
  },
  nextStepHeader: {
    id: 'testStudio.createTestSetWizard.nextStepHeader',
    defaultMessage: 'Next step after this',
    description: 'Heading of a note on the Review step of the Create test set wizard that says what to do once the set is created.',
  },
  emptyNextStep: {
    id: 'testStudio.createTestSetWizard.emptyNextStep',
    defaultMessage:
      'This set is created with no documents. Open it and use <strong>Add documents</strong> to bring some in: processed documents, files in a bucket, a zip upload, or generated documents.',
    description:
      'Body of the "Next step after this" note on the Review step of the Create test set wizard, for the "Start empty" source. <strong> wraps the name of the "Add documents" menu on the test set page.',
  },
  uploadDocumentsNextStep: {
    id: 'testStudio.createTestSetWizard.uploadDocumentsNextStep',
    defaultMessage:
      'This set arrives without ground truth. Open it and choose <strong>Generate draft labels</strong>, then review the documents with the most confidence alerts.',
    description:
      'Body of the "Next step after this" note on the Review step of the Create test set wizard, for the "Upload documents only" source. <strong> wraps the name of the "Generate draft labels" button on the test set page.',
  },
  modalHeader: {
    id: 'testStudio.createTestSetWizard.modalHeader',
    defaultMessage: 'Create or update test set',
    description: 'Heading of the dialog that holds the Create test set wizard.',
  },
  completeRequiredFields: {
    id: 'testStudio.createTestSetWizard.completeRequiredFields',
    defaultMessage: 'Complete the required fields to continue',
    description: 'Error in the Create test set wizard when the user presses Next on the generation form with a required field missing.',
  },
  enterValidName: {
    id: 'testStudio.createTestSetWizard.enterValidName',
    defaultMessage: 'Enter a valid name to continue',
    description: 'Error in the Create test set wizard when the user presses Next with no name or a name that breaks the rules.',
  },
  chooseZipToContinue: {
    id: 'testStudio.createTestSetWizard.chooseZipToContinue',
    defaultMessage: 'Choose a zip file to continue',
    description: 'Error in the Create test set wizard when the user presses Next on an upload source with no zip file chosen.',
  },
  enterPatternToContinue: {
    id: 'testStudio.createTestSetWizard.enterPatternToContinue',
    defaultMessage: 'Enter a file pattern to continue',
    description: 'Error in the Create test set wizard when the user presses Next on the "From files in S3" source with no file pattern.',
  },
  stepNumber: {
    id: 'testStudio.createTestSetWizard.stepNumber',
    defaultMessage: 'Step {stepNumber}',
    description: 'Small label above each step title of the Create test set wizard. {stepNumber} is the step number, from 1.',
  },
  collapsedSteps: {
    id: 'testStudio.createTestSetWizard.collapsedSteps',
    defaultMessage: 'Step {stepNumber} of {stepsCount}',
    description:
      'Progress label of the Create test set wizard on a narrow screen, where the step list is collapsed. {stepNumber} is the current step, {stepsCount} the number of steps.',
  },
  cancelButton: {
    id: 'testStudio.createTestSetWizard.cancelButton',
    defaultMessage: 'Cancel',
    description: 'Button in the footer of the Create test set wizard that closes it without creating anything.',
  },
  previousButton: {
    id: 'testStudio.createTestSetWizard.previousButton',
    defaultMessage: 'Previous',
    description: 'Button in the footer of the Create test set wizard that goes back one step.',
  },
  nextButton: {
    id: 'testStudio.createTestSetWizard.nextButton',
    defaultMessage: 'Next',
    description: 'Button in the footer of the Create test set wizard that goes on to the next step.',
  },
  generateDocumentsButton: {
    id: 'testStudio.createTestSetWizard.generateDocumentsButton',
    defaultMessage: 'Generate documents',
    description:
      'Submit button on the last step of the Create test set wizard for the "Generate synthetic documents" source: starts the generation job. Keep it short.',
  },
  createButton: {
    id: 'testStudio.createTestSetWizard.createButton',
    defaultMessage: 'Create',
    description:
      'Submit button on the last step of the Create test set wizard: creates the test set. Deliberately not "Create test set", the label of the page button that opens the wizard. Keep it short.',
  },
  optional: {
    id: 'testStudio.createTestSetWizard.optional',
    defaultMessage: 'optional',
    description: 'Marker the Create test set wizard shows beside the title of an optional step. Lower case in English.',
  },
  stepChooseSource: {
    id: 'testStudio.createTestSetWizard.stepChooseSource',
    defaultMessage: 'Choose a source',
    description: 'Title of the first step of the Create test set wizard: how the test set gets its documents.',
  },
  stepConfigure: {
    id: 'testStudio.createTestSetWizard.stepConfigure',
    defaultMessage: 'Configure',
    description: 'Title of the second step of the Create test set wizard: the name, description and the fields of the chosen source.',
  },
  stepReview: {
    id: 'testStudio.createTestSetWizard.stepReview',
    defaultMessage: 'Review and create',
    description: 'Title of the last step of the Create test set wizard, which shows what was entered before creating the set.',
  },
});

const logger = new ConsoleLogger('CreateTestSetWizard');

type DocumentClassType = 'SINGLE_CLASS' | 'MULTI_CLASS' | 'PACKET_SPLITTING';

interface CreateTestSetWizardProps {
  visible: boolean;
  onDismiss: () => void;
  /** Called with a human-readable summary after a successful create. */
  onCreated: (message: string) => void;
  /** True when the synthetic-data generator extension is installed. */
  generatorAvailable: boolean;
  /**
   * Called when a generation job starts. Generation is async, so the wizard
   * hands the job back for the caller's progress banner rather than reporting a
   * finished test set.
   */
  onGenerationStarted: (jobId: string, label: string, testSetId: string) => void;
}

/**
 * The folder tree a zip must have, as file and folder names, split around the note at
 * the line under baseline/ (`messages.zipStructureBaselineNote`, the one part to
 * translate, on a line of its own so a long translation never follows a name). The names are what the zip extractor reads, so they stay as they are.
 * Users see these texts and the two placeholders below, so none has an ALL-CAPS name, which the string-debt gate
 * would skip: the gate counts them (ruling 40d).
 */
const zipTreeUntilNote =
  ['my-test-set.zip', '├── input/', '│   ├── document1.pdf', '│   └── document2.pdf', '└── baseline/'].join('\n') + '\n    ';
const zipTreeAfterNote = [
  '',
  '    ├── document1.pdf/',
  '    │   └── sections/1/result.json',
  '    └── document2.pdf/',
  '        └── sections/1/result.json',
].join('\n');

/** An example file pattern, the same in every language. */
const examplePattern = '*.pdf';
/** The format the custom time field takes, kept as is: the time input and the error message name it. */
const timeFormatPlaceholder = 'HH:mm:ss';

const CreateTestSetWizard = ({
  visible,
  onDismiss,
  onCreated,
  generatorAvailable,
  onGenerationStarted,
}: CreateTestSetWizardProps): React.JSX.Element => {
  const intl = useIntl();
  const { formatNumber } = useFormatters();
  const fileTokenFormatters = useFileTokenFormatters();
  const classTypeChoices = documentClassTypeOptions(intl);
  const bucketChoices = bucketOptions(intl);
  const timeFilterChoices = timeFilterOptions(intl);
  const [activeStep, setActiveStep] = useState(0);
  const [source, setSource] = useState<CreateSource>('upload-labeled');

  // Shared fields
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [documentClassType, setDocumentClassType] = useState<SelectProps.Option>(classTypeChoices[0]);

  // Upload fields
  const [files, setFiles] = useState<File[]>([]);

  // Pattern fields
  const [filePattern, setFilePattern] = useState('');
  const [bucket, setBucket] = useState<SelectProps.Option>(bucketChoices[0]);
  const [timeFilter, setTimeFilter] = useState<SelectProps.Option>(timeFilterChoices[0]);
  const [customDate, setCustomDate] = useState('');
  const [customTime, setCustomTime] = useState('00:00:00');
  const [fileCount, setFileCount] = useState(0);
  const [leftOut, setLeftOut] = useState('');
  // The cutoff the count above was computed against. A relative window ("last 24
  // hours") is resolved to an absolute time when the check is sent, and submit
  // sends that same time: resolving it again would move the cutoff later and
  // leave out counted files that aged out in between. The cutoff is a lower
  // bound only, so files added after the check are still copied. Null until a
  // check has answered.
  const [checkedCutoff, setCheckedCutoff] = useState<{ modifiedAfter: string | undefined } | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  // A check's reply describes the bucket, pattern and time filter it was sent
  // with; one landing after any of them changed must not set the count.
  const checkGuard = useRef(createLatestResponseGuard());

  const [error, setError] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);

  const isUpload = source === 'upload-labeled' || source === 'upload-documents';
  const isGenerate = source === 'generate';
  const isEmpty = source === 'empty';
  // Matching a pattern searches a whole bucket, so that source is Admin-only.
  const { isAdmin, canWrite } = useUserRole();
  const quickStartAvailable = useQuickStartAvailable();

  // Shared with the standalone deep-link modal so the two entry points cannot
  // drift. Gated on the branch: inactive it fetches no estimates or test sets.
  const generateForm = useGenerateSyntheticForm({ active: visible && isGenerate });

  /**
   * A changed bucket, pattern or time filter makes the last check's count stale,
   * and its message too ("No files matched", "None of the N ...").
   */
  const clearCheck = () => {
    checkGuard.current.claim();
    setFileCount(0);
    setLeftOut('');
    setCheckedCutoff(null);
    setError('');
  };

  const reset = () => {
    checkGuard.current.claim();
    setActiveStep(0);
    setSource('upload-labeled');
    setName('');
    setDescription('');
    setDocumentClassType(classTypeChoices[0]);
    setFiles([]);
    setFilePattern('');
    setBucket(bucketChoices[0]);
    setTimeFilter(timeFilterChoices[0]);
    setCustomDate('');
    setCustomTime('00:00:00');
    setFileCount(0);
    setLeftOut('');
    setCheckedCutoff(null);
    setError('');
  };

  const close = () => {
    reset();
    onDismiss();
  };

  const getModifiedAfter = (): string | undefined => resolveModifiedAfter(timeFilter.value, customDate, customTime);
  const customDateTimeInvalid = customCutoffIsInvalid(timeFilter.value, customDate, customTime);
  const invalidCustomDateTimeText = intl.formatMessage(modifiedAfterMessages.invalidCustomDateTime);

  const handleCheckFiles = async () => {
    if (!filePattern.trim()) {
      setError(intl.formatMessage(messages.enterPatternFirst));
      return;
    }
    if (customDateTimeInvalid) {
      setError(invalidCustomDateTimeText);
      return;
    }
    const isCurrent = checkGuard.current.claim();
    const modifiedAfter = getModifiedAfter();
    setIsChecking(true);
    setError('');
    try {
      const result = await client.graphql({
        query: listBucketFiles,
        variables: {
          bucketType: bucket.value ?? '',
          filePattern: filePattern.trim(),
          modifiedAfter,
        },
      });
      if (!isCurrent()) return;
      const matched = (result.data?.listBucketFiles ?? []).filter((f): f is string => f !== null);
      // A new set holds nothing yet, so only the .zip matches are left out.
      const split = splitPatternMatches(bucket.value ?? '', matched);
      setFileCount(split.documents.length);
      setCheckedCutoff({ modifiedAfter });
      const leftOutText = formatLeftOut(intl, split);
      setLeftOut(leftOutText);
      if (matched.length === 0) setError(intl.formatMessage(messages.noFilesMatched));
      else if (split.documents.length === 0) {
        setError(intl.formatMessage(patternPreviewMessages.noneToAdd, { count: matched.length, leftOut: leftOutText }));
      }
    } catch (err) {
      logger.error('Error checking files:', err);
      if (isCurrent()) setError(intl.formatMessage(messages.checkFailed, { reason: getErrorMessage(err, intl) }));
    } finally {
      setIsChecking(false);
    }
  };

  /** Server-side name check; returns false when the caller should stop. */
  const nameIsFree = async (): Promise<boolean> => {
    try {
      const result = await client.graphql({
        query: validateTestFileName,
        variables: { fileName: name.trim() },
      });
      const validation = result.data.validateTestFileName;
      if (validation?.exists) {
        setError(intl.formatMessage(messages.nameTaken, { id: validation.testSetId ?? '' }));
        return false;
      }
      return true;
    } catch (err) {
      logger.error('Error validating test set name:', err);
      setError(intl.formatMessage(messages.nameCheckFailed, { reason: getErrorMessage(err, intl) }));
      return false;
    }
  };

  const submitUpload = async () => {
    const zip = files[0];
    if (!zip) {
      setError(intl.formatMessage(messages.chooseZip));
      return;
    }
    // `name` is load-bearing: without it the resolver derives the set's name from the
    // zip's filename, so "my-test-set" + Archive.zip produced a set called "Archive"
    // while the toast below reported the name the server never received.
    const input: {
      fileName: string;
      fileSize: number;
      name: string;
      description: string;
      documentClassType?: DocumentClassType;
    } = { fileName: zip.name, fileSize: zip.size, name: name.trim(), description: description.trim() };
    if (documentClassType.value) {
      input.documentClassType = documentClassType.value as DocumentClassType;
    }

    const result = await client.graphql({ query: addTestSetFromUpload, variables: { input } });
    const response = result.data.addTestSetFromUpload;
    if (!response?.presignedUrl) throw new Error(intl.formatMessage(messages.noUploadUrl));

    const presigned = JSON.parse(response.presignedUrl);
    const formData = new FormData();
    Object.entries(presigned.fields as Record<string, string>).forEach(([key, value]) => formData.append(key, value));
    formData.append('file', zip);
    const uploadResponse = await fetch(presigned.url, { method: 'POST', body: formData });
    if (!uploadResponse.ok) {
      throw new Error(intl.formatMessage(messages.uploadFailed, { status: uploadResponse.status, statusText: uploadResponse.statusText }));
    }

    // Named from the response, not from local state. This previously interpolated the
    // form's `name` — which was never sent — so it confirmed a name the server had not
    // used. Reporting the id the server actually created cannot drift from what happened.
    const createdId = response.testSetId;
    onCreated(
      intl.formatMessage(source === 'upload-documents' ? messages.createdForLabeling : messages.createdFromUpload, {
        name: name.trim(),
        id: createdId,
      }),
    );
  };

  const submitPattern = async () => {
    const variables: {
      name: string;
      description: string;
      filePattern: string;
      bucketType: string;
      fileCount: number;
      modifiedAfter: string | undefined;
      documentClassType?: DocumentClassType;
    } = {
      name: name.trim(),
      description: description.trim(),
      filePattern: filePattern.trim(),
      bucketType: bucket.value ?? '',
      fileCount,
      // Unchecked, there is no count to agree with, so the window is resolved now.
      modifiedAfter: checkedCutoff ? checkedCutoff.modifiedAfter : getModifiedAfter(),
    };
    if (documentClassType.value) {
      variables.documentClassType = documentClassType.value as DocumentClassType;
    }
    await client.graphql({ query: addTestSet, variables });
    onCreated(intl.formatMessage(messages.createdFromPattern, { name: name.trim(), count: fileCount }));
  };

  const submitEmpty = async () => {
    const variables: { name: string; description: string; documentClassType?: DocumentClassType } = {
      name: name.trim(),
      description: description.trim(),
    };
    if (documentClassType.value) {
      variables.documentClassType = documentClassType.value as DocumentClassType;
    }
    const result = await client.graphql({ query: createEmptyTestSet, variables });
    const createdId = result.data?.createEmptyTestSet?.id ?? name.trim();
    onCreated(intl.formatMessage(messages.createdEmpty, { name: name.trim(), id: createdId }));
  };

  const handleSubmit = async () => {
    setError('');
    if (isGenerate) {
      const started = await generateForm.submit();
      if (started) {
        onGenerationStarted(started.jobId, started.label, started.testSetId);
        close();
      }
      return;
    }
    if (!name.trim()) {
      setError(intl.formatMessage(messages.nameRequired));
      return;
    }
    if (!validateTestSetName(name.trim())) {
      setError(intl.formatMessage(messages.nameRules));
      return;
    }
    if (description && !validateDescription(description.trim())) {
      setError(intl.formatMessage(messages.descriptionTooLong));
      return;
    }
    if (source === 'existing-files' && customDateTimeInvalid) {
      setError(invalidCustomDateTimeText);
      return;
    }
    if (!(await nameIsFree())) return;

    setIsSubmitting(true);
    try {
      if (isEmpty) await submitEmpty();
      else if (isUpload) await submitUpload();
      else await submitPattern();
      close();
    } catch (err) {
      logger.error('Error creating test set:', err);
      setError(intl.formatMessage(messages.createFailed, { reason: getErrorMessage(err, intl) }));
    } finally {
      setIsSubmitting(false);
    }
  };

  const sourceMeta = CREATE_SOURCES.find((s) => s.value === source);
  const strong = (chunks: React.ReactNode[]) => <strong>{chunks}</strong>;

  /**
   * The configuration prerequisite, stated on Configure rather than the source
   * step: by then the source is known, so the note names what that source needs.
   * Uploading verified labels needs no configuration; uploading bare documents
   * does, because draft labeling has to be told what to extract.
   */
  const configPrerequisite =
    source === 'upload-labeled' || isEmpty ? null : (
      <Alert
        type="info"
        header={intl.formatMessage(source === 'generate' ? messages.generationNeedsConfiguration : messages.labelingNeedsConfiguration)}
      >
        <SpaceBetween size="xxs">
          <Box>
            <FormattedMessage
              {...(source === 'generate'
                ? messages.generateConfigurationNote
                : source === 'existing-files'
                  ? messages.existingFilesConfigurationNote
                  : messages.uploadDocumentsConfigurationNote)}
            />
          </Box>
          <Box fontSize="body-s">
            <FormattedMessage
              {...(quickStartAvailable ? messages.noConfigurationWithQuickStart : messages.noConfiguration)}
              values={{ link: (chunks: React.ReactNode[]) => <Link href={`#${DISCOVERY_PATH}`}>{chunks}</Link> }}
            />
          </Box>
        </SpaceBetween>
      </Alert>
    );

  const sourceStep = (
    <SpaceBetween size="l">
      <FormField label={intl.formatMessage(messages.sourceQuestion)} stretch>
        <Tiles
          value={source}
          onChange={({ detail }) => {
            setSource(detail.value as CreateSource);
            setError('');
          }}
          items={CREATE_SOURCES.filter(
            (s) => (s.value !== 'generate' || (generatorAvailable && canWrite)) && (s.value !== 'existing-files' || isAdmin),
          ).map((s) => ({
            value: s.value,
            label: intl.formatMessage(s.label),
            description: intl.formatMessage(messages.sourceTileDescription, {
              description: intl.formatMessage(s.description),
              outcome: intl.formatMessage(s.outcome),
            }),
          }))}
        />
      </FormField>
      {!generatorAvailable && (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.generatorNotInstalled} />
        </Box>
      )}
      {!isAdmin && (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.patternAdminsOnly} />
        </Box>
      )}
      {generatorAvailable && !canWrite && (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.generateWritersOnly} />
        </Box>
      )}
    </SpaceBetween>
  );

  // Generation collects its own destination name, which may be an existing set, so
  // it skips the shared name/description/class fields.
  const configureStep = isGenerate ? (
    <SpaceBetween size="l">
      {configPrerequisite}
      {generateForm.fields}
    </SpaceBetween>
  ) : (
    <SpaceBetween size="l">
      {error && <Alert type="error">{error}</Alert>}
      {configPrerequisite}

      <FormField
        label={intl.formatMessage(messages.nameLabel)}
        description={intl.formatMessage(messages.nameDescription)}
        errorText={name && !validateTestSetName(name) ? intl.formatMessage(messages.invalidName) : ''}
      >
        <Input value={name} onChange={({ detail }) => setName(detail.value)} placeholder={intl.formatMessage(messages.namePlaceholder)} />
      </FormField>

      <FormField
        label={intl.formatMessage(messages.descriptionLabel)}
        errorText={description && !validateDescription(description) ? intl.formatMessage(messages.descriptionTooLongShort) : ''}
      >
        <Input
          value={description}
          onChange={({ detail }) => setDescription(detail.value)}
          placeholder={intl.formatMessage(messages.descriptionPlaceholder)}
        />
      </FormField>

      <FormField label={intl.formatMessage(messages.classTypeLabel)} description={intl.formatMessage(messages.classTypeDescription)}>
        <Select
          selectedOption={inUiLanguage(classTypeChoices, documentClassType)}
          onChange={({ detail }) => setDocumentClassType(detail.selectedOption)}
          options={classTypeChoices}
        />
      </FormField>

      {isUpload && (
        <FormField
          label={intl.formatMessage(messages.zipFileLabel)}
          description={intl.formatMessage(
            source === 'upload-documents' ? messages.zipDocumentsOnlyDescription : messages.zipLabeledDescription,
          )}
        >
          <SpaceBetween size="s">
            <FileUpload
              onChange={({ detail }) => {
                setFiles(detail.value);
                setError('');
              }}
              value={files}
              accept=".zip"
              showFileSize
              constraintText={intl.formatMessage(messages.zipConstraint)}
              i18nStrings={{
                // The chosen zip's size and date in the UI's language; Cloudscape's defaults are English only.
                ...fileTokenFormatters,
                uploadButtonText: () => intl.formatMessage(messages.chooseZipButton),
                dropzoneText: () => intl.formatMessage(messages.dropZip),
                removeFileAriaLabel: (i: number) => intl.formatMessage(messages.removeFile, { fileNumber: i + 1 }),
                errorIconAriaLabel: intl.formatMessage(messages.errorIcon),
                warningIconAriaLabel: intl.formatMessage(messages.warningIcon),
              }}
            />
            <ExpandableSection headerText={intl.formatMessage(messages.requiredZipStructure)} variant="footer">
              <Box variant="code">
                <pre style={{ margin: 0, fontSize: 12, whiteSpace: 'pre-wrap' }}>
                  {zipTreeUntilNote}
                  <FormattedMessage {...messages.zipStructureBaselineNote} />
                  {zipTreeAfterNote}
                </pre>
              </Box>
            </ExpandableSection>
          </SpaceBetween>
        </FormField>
      )}

      {source === 'existing-files' && (
        <>
          <FormField label={intl.formatMessage(messages.bucketLabel)} description={intl.formatMessage(messages.bucketDescription)}>
            <Select
              selectedOption={inUiLanguage(bucketChoices, bucket)}
              onChange={({ detail }) => {
                setBucket(detail.selectedOption);
                clearCheck();
              }}
              options={bucketChoices}
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.filePatternLabel)}
            description={intl.formatMessage(messages.filePatternDescription)}
          >
            <Input
              value={filePattern}
              onChange={({ detail }) => {
                setFilePattern(detail.value);
                clearCheck();
              }}
              placeholder={examplePattern}
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.modifiedAfterLabel)}
            description={intl.formatMessage(messages.modifiedAfterDescription)}
          >
            <Select
              selectedOption={inUiLanguage(timeFilterChoices, timeFilter)}
              onChange={({ detail }) => {
                setTimeFilter(detail.selectedOption);
                clearCheck();
              }}
              options={timeFilterChoices}
            />
          </FormField>
          {timeFilter.value === 'custom' && (
            <ColumnLayout columns={2}>
              <FormField
                label={intl.formatMessage(messages.dateLabel)}
                errorText={customDateTimeInvalid && invalidCustomField(customDate) === 'date' ? invalidCustomDateTimeText : undefined}
              >
                <DatePicker
                  value={customDate}
                  onChange={({ detail }) => {
                    setCustomDate(detail.value);
                    clearCheck();
                  }}
                  placeholder={intl.formatMessage(messages.datePlaceholder)}
                  openCalendarAriaLabel={(selectedDate) =>
                    selectedDate
                      ? intl.formatMessage(messages.chooseDateSelected, { date: selectedDate })
                      : intl.formatMessage(messages.chooseDate)
                  }
                />
              </FormField>
              <FormField
                label={intl.formatMessage(messages.timeLabel)}
                constraintText={intl.formatMessage(modifiedAfterMessages.customTimeIsUtc)}
                errorText={customDateTimeInvalid && invalidCustomField(customDate) === 'time' ? invalidCustomDateTimeText : undefined}
              >
                <TimeInput
                  value={customTime}
                  onChange={({ detail }) => {
                    setCustomTime(detail.value);
                    clearCheck();
                  }}
                  format="hh:mm:ss"
                  placeholder={timeFormatPlaceholder}
                />
              </FormField>
            </ColumnLayout>
          )}
          <SpaceBetween direction="horizontal" size="xs" alignItems="center">
            <Button onClick={handleCheckFiles} loading={isChecking}>
              <FormattedMessage {...messages.checkMatchingFiles} />
            </Button>
            {fileCount > 0 && (
              <StatusIndicator type="success">
                {intl.formatMessage(patternPreviewMessages.filesToAdd, { count: fileCount })}
                {leftOut ? ` ${intl.formatMessage(patternPreviewMessages.leftOutNote, { leftOut })}` : ''}
              </StatusIndicator>
            )}
          </SpaceBetween>
          {bucket.value === 'input' && (
            <Alert type="info">
              <FormattedMessage {...messages.inputBucketNote} />
            </Alert>
          )}
        </>
      )}
    </SpaceBetween>
  );

  const reviewStep = isGenerate ? (
    <SpaceBetween size="l">
      {generateForm.error && (
        <Alert type="error" header={intl.formatMessage(messages.generationFailed)}>
          {generateForm.error}
        </Alert>
      )}
      <KeyValuePairs columns={2} items={generateForm.summary} />
      <Alert type="info" header={intl.formatMessage(messages.backgroundJobHeader)}>
        <FormattedMessage {...messages.backgroundJobBody} />
      </Alert>
    </SpaceBetween>
  ) : (
    <SpaceBetween size="l">
      {error && <Alert type="error">{error}</Alert>}
      <KeyValuePairs
        columns={2}
        items={[
          { label: intl.formatMessage(messages.reviewSource), value: sourceMeta ? intl.formatMessage(sourceMeta.label) : source },
          { label: intl.formatMessage(messages.reviewOutcome), value: sourceMeta ? intl.formatMessage(sourceMeta.outcome) : '' },
          { label: intl.formatMessage(messages.reviewName), value: name || '—' },
          { label: intl.formatMessage(messages.reviewDescription), value: description || '—' },
          { label: intl.formatMessage(messages.reviewClassType), value: inUiLanguage(classTypeChoices, documentClassType).label ?? '' },
          ...(isEmpty
            ? []
            : isUpload
              ? [{ label: intl.formatMessage(messages.reviewZipFile), value: files[0]?.name ?? '—' }]
              : [
                  { label: intl.formatMessage(messages.reviewBucket), value: inUiLanguage(bucketChoices, bucket).label ?? '' },
                  { label: intl.formatMessage(messages.reviewPattern), value: filePattern || '—' },
                  {
                    label: intl.formatMessage(messages.reviewFilesToAdd),
                    value: fileCount > 0 ? formatNumber(fileCount) : intl.formatMessage(messages.notChecked),
                  },
                ]),
        ]}
      />
      {isEmpty && (
        <Alert type="info" header={intl.formatMessage(messages.nextStepHeader)}>
          <FormattedMessage {...messages.emptyNextStep} values={{ strong }} />
        </Alert>
      )}
      {source === 'upload-documents' && (
        <Alert type="info" header={intl.formatMessage(messages.nextStepHeader)}>
          <FormattedMessage {...messages.uploadDocumentsNextStep} values={{ strong }} />
        </Alert>
      )}
    </SpaceBetween>
  );

  return (
    <Modal visible={visible} onDismiss={close} header={intl.formatMessage(messages.modalHeader)} size="large">
      <Wizard
        activeStepIndex={activeStep}
        onNavigate={({ detail }) => {
          // Validate on forward navigation so incomplete input is caught per step
          // rather than at submit.
          if (detail.requestedStepIndex > activeStep) {
            if (activeStep === 1 && isGenerate) {
              if (!generateForm.canSubmit) {
                setError(intl.formatMessage(messages.completeRequiredFields));
                return;
              }
            } else if (activeStep === 1) {
              if (!name.trim() || !validateTestSetName(name.trim())) {
                setError(intl.formatMessage(messages.enterValidName));
                return;
              }
              if (isUpload && files.length === 0) {
                setError(intl.formatMessage(messages.chooseZipToContinue));
                return;
              }
              if (source === 'existing-files' && !filePattern.trim()) {
                setError(intl.formatMessage(messages.enterPatternToContinue));
                return;
              }
              if (source === 'existing-files' && customDateTimeInvalid) {
                setError(invalidCustomDateTimeText);
                return;
              }
            }
          }
          setError('');
          setActiveStep(detail.requestedStepIndex);
        }}
        onCancel={close}
        onSubmit={handleSubmit}
        isLoadingNextStep={isSubmitting || generateForm.submitting}
        i18nStrings={{
          stepNumberLabel: (n) => intl.formatMessage(messages.stepNumber, { stepNumber: n }),
          collapsedStepsLabel: (n, total) => intl.formatMessage(messages.collapsedSteps, { stepNumber: n, stepsCount: total }),
          cancelButton: intl.formatMessage(messages.cancelButton),
          previousButton: intl.formatMessage(messages.previousButton),
          nextButton: intl.formatMessage(messages.nextButton),
          // "Create", not "Create test set": the page behind this wizard has its own
          // "Create test set" button, so both were on screen at once reading identically.
          // Position disambiguates them for a sighted user and nothing does for a screen
          // reader — and it is genuinely ambiguous, since one opens the wizard and the
          // other commits it. The wizard's own footer has all the context it needs.
          submitButton: intl.formatMessage(isGenerate ? messages.generateDocumentsButton : messages.createButton),
          optional: intl.formatMessage(messages.optional),
        }}
        steps={[
          { title: intl.formatMessage(messages.stepChooseSource), content: sourceStep },
          { title: intl.formatMessage(messages.stepConfigure), content: configureStep },
          { title: intl.formatMessage(messages.stepReview), content: reviewStep },
        ]}
      />
    </Modal>
  );
};

export default CreateTestSetWizard;
