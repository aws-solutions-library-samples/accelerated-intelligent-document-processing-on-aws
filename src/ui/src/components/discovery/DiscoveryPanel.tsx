// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable prettier/prettier */
/* eslint-disable react/no-array-index-key */
/* eslint-disable @typescript-eslint/no-explicit-any */

// src/components/discovery/DiscoveryPanel.jsx
import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Button,
  Container,
  Header,
  SpaceBetween,
  FormField,
  StatusIndicator,
  Alert,
  Input,
  Table,
  Box,
  TextContent,
  ColumnLayout,
  Select,
  ExpandableSection,
  Badge,
  Link,
  TextFilter,
  Tiles,
  RadioGroup,
  Pagination,
  CollectionPreferences,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';

import { uploadDiscoveryDocument, listDiscoveryJobs, deleteDiscoveryJob, autoDetectSections } from '../../graphql/generated';
import { parseMultiInstanceHint } from './multiInstanceHint';
import { sortJobs } from './sortJobs';
import useSettingsContext from '../../contexts/settings';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatSaid, say, saidOfError, type Said } from './localizedText';
import { isReplaceOnActive, replaceGuardMessages } from './replaceGuard';
import { DEFAULT_TIME_RANGE, timeRangeOptions } from './timeRanges';
import { getJsonValidationError } from '../common/utilities';
import { formatConfigVersionLink } from '../test-studio/utils/configVersionUtils';
import type { ConfigVersion } from '../test-studio/utils/configVersionUtils';
import { useNavigate } from 'react-router';
import { DISCOVERY_JOB_PATH } from '../../routes/constants';
import { SUPPORTED_DISCOVERY_EXTENSIONS } from '../common/constants';
import PdfPageSelector from './PdfPageSelector';
import type { PageRange } from './PdfPageSelector';
import CreateConfigProfileModal from '../common/CreateConfigProfileModal';
import { formatFixed as formatFixedIn, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';
import { FormattedMessage, defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { discoveryWarningMessages, parseDiscoveryWarnings } from './discovery-warnings';
import { isGroupWithReplace, normalizePolicyGroup, policyGroupMessages, policyGroupProblem, uploadGroupVariables } from './policyGroup';
import PolicyGroupField from './PolicyGroupField';
import PolicyGroupChangeField from './PolicyGroupChangeField';
import usePolicyGroupChange from '../../hooks/use-policy-group-change';
import useUserRole from '../../hooks/use-user-role';
import { describeServerText, UiError } from '../../hooks/utils/graphql-error';
import { useProfileCreateAbility } from '../common/profileCreateScope';
import { writableProfileMessages, writableProfileOptions } from './writableProfiles';

const client = generateClient();

const messages = defineMessages<{
  title: NoMessageValues;
  bucketMissing: NoMessageValues;
  loadJobsFailed: { readonly message: string };
  groundTruthNotJson: NoMessageValues;
  groundTruthEmpty: NoMessageValues;
  groundTruthInvalid: { readonly message: string };
  groundTruthReadFailed: NoMessageValues;
  uploadHttpError: { readonly status: number };
  selectDocument: NoMessageValues;
  defaultReadOnly: NoMessageValues;
  creatingJob: NoMessageValues;
  creatingJobs: { readonly count: number };
  putNotSupported: NoMessageValues;
  uploadingDocument: { readonly size: string };
  uploadingGroundTruth: NoMessageValues;
  refreshingJobs: NoMessageValues;
  uploadProcessFailed: { readonly message: string };
  deleteFailed: { readonly message: string };
  statusCompleted: NoMessageValues;
  statusFailed: NoMessageValues;
  statusInProgress: NoMessageValues;
  statusPending: NoMessageValues;
  statusOptimizing: NoMessageValues;
  statusOptimized: NoMessageValues;
  statusOptimizationFailed: NoMessageValues;
  recordsInSample: { readonly count: number };
  optimizationCompleted: NoMessageValues;
  discoveryCompleted: NoMessageValues;
  unknownError: NoMessageValues;
  showErrorDetails: NoMessageValues;
  optimizingBlueprint: NoMessageValues;
  waitingInQueue: NoMessageValues;
  pageRangeBadge: { readonly range: string };
  columnDocument: NoMessageValues;
  columnConfigProfile: NoMessageValues;
  columnStatus: NoMessageValues;
  columnCreated: NoMessageValues;
  columnDuration: NoMessageValues;
  columnResult: NoMessageValues;
  columnJobId: NoMessageValues;
  importantNoticeHeader: NoMessageValues;
  importantNotice: NoMessageValues;
  intro: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescriptionAdmin: NoMessageValues;
  profilesLoading: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  createProfile: NoMessageValues;
  defaultProfileReadOnly: { readonly strong: MessageTag };
  saveModeLabel: NoMessageValues;
  saveModeDescription: NoMessageValues;
  saveModeAdd: NoMessageValues;
  saveModeAddDescription: NoMessageValues;
  saveModeReplace: NoMessageValues;
  saveModeReplaceDescription: NoMessageValues;
  replaceWarning: { readonly profile: string; readonly strong: MessageTag };
  documentFileLabel: NoMessageValues;
  documentFileDescription: NoMessageValues;
  selectedFile: { readonly name: string };
  discoveryModeLabel: NoMessageValues;
  modeSingle: NoMessageValues;
  modeSingleDescription: NoMessageValues;
  modeMulti: NoMessageValues;
  modeMultiDescription: NoMessageValues;
  groundTruthLabel: NoMessageValues;
  groundTruthDescription: NoMessageValues;
  validatingJson: NoMessageValues;
  selectedGroundTruth: { readonly name: string };
  autoDetectFailed: { readonly message: string };
  advancedOptions: NoMessageValues;
  folderPrefixLabel: NoMessageValues;
  folderPrefixDescription: NoMessageValues;
  folderPrefixPlaceholder: NoMessageValues;
  startDiscoverySections: { readonly count: number };
  startDiscovery: NoMessageValues;
  uploadResults: NoMessageValues;
  uploadTypeDocument: NoMessageValues;
  uploadTypeGroundTruth: NoMessageValues;
  uploadSucceeded: { readonly type: string; readonly file: string };
  uploadFailed: { readonly type: string; readonly file: string; readonly error: string };
  loadingJobs: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyFiltered: NoMessageValues;
  emptyNoJobs: NoMessageValues;
  refreshJobs: NoMessageValues;
  deleteJobs: NoMessageValues;
  jobsHeader: NoMessageValues;
  preferencesTitle: NoMessageValues;
  confirm: NoMessageValues;
  cancel: NoMessageValues;
  pageSizeTitle: NoMessageValues;
  pageSizeOption: { readonly count: number };
  visibleColumnsTitle: NoMessageValues;
  jobProperties: NoMessageValues;
  createProfileInfo: NoMessageValues;
}>({
  title: {
    id: 'discovery.panel.title',
    defaultMessage: 'Discovery',
    description: 'Heading of the container of the Discovery upload form, on the Single Document and Policy Discovery tabs.',
  },
  bucketMissing: {
    id: 'discovery.panel.bucketMissing',
    defaultMessage: 'Discovery bucket not configured',
    description: 'Error shown on the Discovery tabs when this deployment has no Discovery storage bucket set up.',
  },
  loadJobsFailed: {
    id: 'discovery.panel.loadJobsFailed',
    defaultMessage: 'Failed to load discovery jobs: {message}',
    description: 'Error shown above the Discovery upload form when the list of discovery jobs cannot be loaded. {message} is the reason, shown as received.',
  },
  groundTruthNotJson: {
    id: 'discovery.panel.groundTruthNotJson',
    defaultMessage: 'Ground truth file must be a JSON file',
    description: 'Error shown when the file chosen as ground truth on the Discovery form is not a .json file.',
  },
  groundTruthEmpty: {
    id: 'discovery.panel.groundTruthEmpty',
    defaultMessage: 'Ground truth file is empty. Please select a valid JSON file.',
    description: 'Error shown when the ground truth file chosen on the Discovery form has no content.',
  },
  groundTruthInvalid: {
    id: 'discovery.panel.groundTruthInvalid',
    defaultMessage: 'Invalid JSON format in ground truth file: {message}',
    description:
      'Error shown when the ground truth file chosen on the Discovery form is not valid JSON. {message} says what is wrong with the file; it comes from a shared helper and is shown as it is.',
  },
  groundTruthReadFailed: {
    id: 'discovery.panel.groundTruthReadFailed',
    defaultMessage: 'Failed to read ground truth file',
    description: 'Error shown when the browser cannot read the ground truth file chosen on the Discovery form.',
  },
  uploadHttpError: {
    id: 'discovery.panel.uploadHttpError',
    defaultMessage: 'HTTP error! status: {status}',
    description:
      'Reason shown after "Failed - " in the Upload Results of the Discovery form when storing a file is refused. {status} is the HTTP status code, such as 403.',
  },
  selectDocument: {
    id: 'discovery.panel.selectDocument',
    defaultMessage: 'Please select a document file to upload',
    description: 'Error shown when Start Discovery is used on the Discovery form before a document is chosen.',
  },
  defaultReadOnly: {
    id: 'discovery.panel.defaultReadOnly',
    defaultMessage: 'The "default" configuration profile is read-only. Create a new profile to save the discovered schema.',
    description:
      'Error shown on the Discovery form when Start Discovery is used with the built-in configuration profile named default, which cannot be changed. "default" is the profile name as stored.',
  },
  creatingJob: {
    id: 'discovery.panel.creatingJob',
    defaultMessage: 'Creating discovery job...',
    description: 'Progress text next to the Start Discovery button while the single discovery job is created.',
  },
  creatingJobs: {
    id: 'discovery.panel.creatingJobs',
    defaultMessage: '{count, plural, one {Creating # discovery job...} other {Creating # discovery jobs...}}',
    description:
      'Progress text next to the Start Discovery button while the discovery jobs of a multi-section PDF are created. {count} is the number of page ranges, one job per range.',
  },
  putNotSupported: {
    id: 'discovery.panel.putNotSupported',
    defaultMessage: 'Server returned PUT method which is not supported. Please update your backend code.',
    description:
      'Reason shown after "Upload process failed: " on the Discovery form when the server asks for a PUT upload, which this page does not support. PUT is the HTTP method name.',
  },
  uploadingDocument: {
    id: 'discovery.panel.uploadingDocument',
    defaultMessage: 'Uploading document to S3 ({size} MB)...',
    description:
      'Progress text next to the Start Discovery button while the document is uploaded to the S3 storage bucket. {size} is the file size in megabytes, already formatted for the language.',
  },
  uploadingGroundTruth: {
    id: 'discovery.panel.uploadingGroundTruth',
    defaultMessage: 'Uploading ground truth file...',
    description: 'Progress text next to the Start Discovery button while the ground truth file is uploaded.',
  },
  refreshingJobs: {
    id: 'discovery.panel.refreshingJobs',
    defaultMessage: 'Refreshing jobs list...',
    description: 'Progress text next to the Start Discovery button while the jobs table is reloaded after an upload.',
  },
  uploadProcessFailed: {
    id: 'discovery.panel.uploadProcessFailed',
    defaultMessage: 'Upload process failed: {message}',
    description: 'Error shown above the Discovery upload form when starting a discovery fails. {message} is the reason.',
  },
  deleteFailed: {
    id: 'discovery.panel.deleteFailed',
    defaultMessage: 'Failed to delete jobs: {message}',
    description: 'Error shown above the Discovery upload form when deleting the selected discovery jobs fails. {message} is the reason given by the server, shown as received.',
  },
  statusCompleted: {
    id: 'discovery.panel.statusCompleted',
    defaultMessage: 'Completed',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the job finished.',
  },
  statusFailed: {
    id: 'discovery.panel.statusFailed',
    defaultMessage: 'Failed',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the job failed.',
  },
  statusInProgress: {
    id: 'discovery.panel.statusInProgress',
    defaultMessage: 'In Progress',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the job is running.',
  },
  statusPending: {
    id: 'discovery.panel.statusPending',
    defaultMessage: 'Pending',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the job has not started yet.',
  },
  statusOptimizing: {
    id: 'discovery.panel.statusOptimizing',
    defaultMessage: 'Optimizing',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the blueprint of the discovered class is being optimized after discovery.',
  },
  statusOptimized: {
    id: 'discovery.panel.statusOptimized',
    defaultMessage: 'Optimized',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the blueprint optimization finished.',
  },
  statusOptimizationFailed: {
    id: 'discovery.panel.statusOptimizationFailed',
    defaultMessage: 'Optimization Failed',
    description: 'Status of a discovery job in the Status column of the Discovery jobs table: the blueprint optimization failed.',
  },
  recordsInSample: {
    id: 'discovery.panel.recordsInSample',
    defaultMessage: '{count, plural, one {# record in sample} other {# records in sample}}',
    description:
      'Badge in the Result column of the Discovery jobs table when the sample document held several records of the discovered class. {count} is the number of records found.',
  },
  optimizationCompleted: {
    id: 'discovery.panel.optimizationCompleted',
    defaultMessage: 'Blueprint optimization completed',
    description: 'Text in the Result column of the Discovery jobs table when the blueprint optimization finished and the job gave no message of its own.',
  },
  discoveryCompleted: {
    id: 'discovery.panel.discoveryCompleted',
    defaultMessage: 'Discovery completed',
    description: 'Text in the Result column of the Discovery jobs table for a finished job that gave no message and found no class name.',
  },
  unknownError: {
    id: 'discovery.panel.unknownError',
    defaultMessage: 'Unknown error',
    description: 'Error text in the Result column of the Discovery jobs table for a failed job that gave no reason.',
  },
  showErrorDetails: {
    id: 'discovery.panel.showErrorDetails',
    defaultMessage: 'Show error details',
    description: 'Header of the collapsed section in the Result column of the Discovery jobs table that holds the error of a failed job.',
  },
  optimizingBlueprint: {
    id: 'discovery.panel.optimizingBlueprint',
    defaultMessage: 'Optimizing blueprint...',
    description: 'Text in the Result column of the Discovery jobs table while the blueprint is optimized and the job gave no message of its own.',
  },
  waitingInQueue: {
    id: 'discovery.panel.waitingInQueue',
    defaultMessage: 'Waiting in queue...',
    description: 'Text in the Result column of the Discovery jobs table for a pending job that has not given a status message yet.',
  },
  pageRangeBadge: {
    id: 'discovery.panel.pageRangeBadge',
    defaultMessage: 'pp {range}',
    description:
      'Badge after the document name in the Discovery jobs table, for a job that covers some pages of a PDF. "pp" abbreviates "pages". {range} is the page range as stored, such as 1-3.',
  },
  columnDocument: {
    id: 'discovery.panel.columnDocument',
    defaultMessage: 'Document',
    description: 'Column header of the Discovery jobs table: the name of the document analyzed. Also its entry in the visible-columns preferences.',
  },
  columnConfigProfile: {
    id: 'discovery.panel.columnConfigProfile',
    defaultMessage: 'Config Profile',
    description: 'Column header of the Discovery jobs table: the configuration profile the job saves into. Also its entry in the visible-columns preferences.',
  },
  columnStatus: {
    id: 'discovery.panel.columnStatus',
    defaultMessage: 'Status',
    description: 'Column header of the Discovery jobs table: the status of the job. Also its entry in the visible-columns preferences.',
  },
  columnCreated: {
    id: 'discovery.panel.columnCreated',
    defaultMessage: 'Created',
    description: 'Column header of the Discovery jobs table: when the job was created. Also its entry in the visible-columns preferences.',
  },
  columnDuration: {
    id: 'discovery.panel.columnDuration',
    defaultMessage: 'Duration',
    description: 'Column header of the Discovery jobs table: how long the job ran, in minutes and seconds. Also its entry in the visible-columns preferences.',
  },
  columnResult: {
    id: 'discovery.panel.columnResult',
    defaultMessage: 'Result',
    description: 'Column header of the Discovery jobs table: the class found or the error. Also its entry in the visible-columns preferences.',
  },
  columnJobId: {
    id: 'discovery.panel.columnJobId',
    defaultMessage: 'Job ID',
    description: 'Column header of the Discovery jobs table: the identifier of the job. Also its entry in the visible-columns preferences.',
  },
  importantNoticeHeader: {
    id: 'discovery.panel.importantNoticeHeader',
    defaultMessage: 'Important Notice',
    description: 'Header of the warning at the top of the Discovery upload form.',
  },
  importantNotice: {
    id: 'discovery.panel.importantNotice',
    defaultMessage:
      'Use the Discovery feature in non-production environments to discover class models from documents and images. Discovery creates a starting point, not a final class model config. Be sure to inspect, test and refine the generated custom class configuration before exporting it to production.',
    description: 'Body of the warning at the top of the Discovery upload form.',
  },
  intro: {
    id: 'discovery.panel.intro',
    defaultMessage:
      'Upload a document to start a discovery analysis. The system will use AI to analyze the document structure and generate a document class schema. Optionally upload ground truth data (JSON) to guide the discovery.',
    description: 'Introduction paragraph above the Discovery upload form.',
  },
  profileLabel: {
    id: 'discovery.panel.profileLabel',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the drop-down where the user picks the configuration profile the discovered schema is saved into.',
  },
  profileDescriptionAdmin: {
    id: 'discovery.panel.profileDescriptionAdmin',
    defaultMessage: 'Select which configuration profile to save the discovered document schema to, or create a new one',
    description: 'Help text of the configuration profile drop-down on the Discovery form, shown to an Admin.',
  },
  profilesLoading: {
    id: 'discovery.panel.profilesLoading',
    defaultMessage: 'Loading profiles...',
    description: 'Placeholder and loading text of the configuration profile drop-down on the Discovery form while the profiles load.',
  },
  profilePlaceholder: {
    id: 'discovery.panel.profilePlaceholder',
    defaultMessage: 'Select configuration profile',
    description: 'Placeholder of the configuration profile drop-down on the Discovery form.',
  },
  createProfile: {
    id: 'discovery.panel.createProfile',
    defaultMessage: 'Create profile',
    description: 'Button beside the configuration profile drop-down on the Discovery form that opens the dialog to create a new profile.',
  },
  defaultProfileReadOnly: {
    id: 'discovery.panel.defaultProfileReadOnly',
    defaultMessage:
      'The <strong>default</strong> configuration profile is read-only and cannot be overwritten by discovery. Click <strong>Create profile</strong> to save the discovered schema to a new configuration profile (it will be seeded from <strong>default</strong>).',
    description:
      'Warning shown on the Discovery form when the built-in configuration profile named default is selected. "default" is the profile name as stored; "Create profile" names the button beside the drop-down. Both are shown in bold.',
  },
  saveModeLabel: {
    id: 'discovery.panel.saveModeLabel',
    defaultMessage: 'Save mode',
    description: 'Label of the choice, on the Discovery form, between adding the discovered classes to the profile and replacing its schema.',
  },
  saveModeDescription: {
    id: 'discovery.panel.saveModeDescription',
    defaultMessage: "Choose whether discovered classes are added to the profile's existing schema or replace it",
    description: 'Help text of the Save mode choice on the Discovery form.',
  },
  saveModeAdd: {
    id: 'discovery.panel.saveModeAdd',
    defaultMessage: 'Add to existing schema',
    description: 'Save mode option on the Discovery form: keep the profile\'s classes and add the discovered ones.',
  },
  saveModeAddDescription: {
    id: 'discovery.panel.saveModeAddDescription',
    defaultMessage: 'Keep the existing document classes and add/update discovered ones (classes with the same name are overwritten).',
    description: 'Explanation of the Add to existing schema save mode on the Discovery form.',
  },
  saveModeReplace: {
    id: 'discovery.panel.saveModeReplace',
    defaultMessage: 'Replace existing schema',
    description: 'Save mode option on the Discovery form: remove the profile\'s classes first and save only the discovered ones.',
  },
  saveModeReplaceDescription: {
    id: 'discovery.panel.saveModeReplaceDescription',
    defaultMessage: 'Remove all existing document classes in the selected profile, then save only the newly discovered ones.',
    description: 'Explanation of the Replace existing schema save mode on the Discovery form.',
  },
  replaceWarning: {
    id: 'discovery.panel.replaceWarning',
    defaultMessage:
      'Replace mode removes all existing document classes in profile <strong>{profile}</strong> <strong>immediately, before discovery runs</strong>, then saves the newly discovered schema. If discovery fails, the profile is left with no classes. This cannot be undone — consider creating a new profile instead.',
    description:
      'Warning shown on the Discovery form when Replace existing schema is chosen. {profile} is the name of the selected configuration profile, shown as stored, in bold; the second bold phrase stresses when the classes are removed.',
  },
  documentFileLabel: {
    id: 'discovery.panel.documentFileLabel',
    defaultMessage: 'Document File',
    description: 'Label of the file picker for the document to analyze, on the Discovery form.',
  },
  documentFileDescription: {
    id: 'discovery.panel.documentFileDescription',
    defaultMessage: 'Select the document to analyze',
    description: 'Help text of the document file picker on the Discovery form.',
  },
  selectedFile: {
    id: 'discovery.panel.selectedFile',
    defaultMessage: 'Selected: {name}',
    description: 'Confirmation under the document file picker of the Discovery form. {name} is the name of the file chosen, shown as it is.',
  },
  discoveryModeLabel: {
    id: 'discovery.panel.discoveryModeLabel',
    defaultMessage: 'Discovery Mode',
    description: 'Label of the choice, shown for a PDF on the Single Document tab, between discovering one class from the whole document and several from page ranges.',
  },
  modeSingle: {
    id: 'discovery.panel.modeSingle',
    defaultMessage: 'Single Section Document',
    description: 'Discovery mode option: the whole PDF is one section of one document type.',
  },
  modeSingleDescription: {
    id: 'discovery.panel.modeSingleDescription',
    defaultMessage: 'Discover one class from the entire document, with optional ground truth',
    description: 'Explanation of the Single Section Document discovery mode.',
  },
  modeMulti: {
    id: 'discovery.panel.modeMulti',
    defaultMessage: 'Multi-Section Package',
    description: 'Discovery mode option: the PDF holds several sections of different document types, each defined by a page range.',
  },
  modeMultiDescription: {
    id: 'discovery.panel.modeMultiDescription',
    defaultMessage: 'Define page ranges to discover multiple classes from different sections',
    description: 'Explanation of the Multi-Section Package discovery mode.',
  },
  groundTruthLabel: {
    id: 'discovery.panel.groundTruthLabel',
    defaultMessage: 'Ground Truth File (optional)',
    description: 'Label of the optional file picker for the ground truth JSON file on the Discovery form.',
  },
  groundTruthDescription: {
    id: 'discovery.panel.groundTruthDescription',
    defaultMessage: 'JSON file with expected field structure to guide discovery',
    description: 'Help text of the ground truth file picker on the Discovery form.',
  },
  validatingJson: {
    id: 'discovery.panel.validatingJson',
    defaultMessage: 'Validating JSON format...',
    description: 'Status shown under the ground truth file picker while the file is checked to be valid JSON.',
  },
  selectedGroundTruth: {
    id: 'discovery.panel.selectedGroundTruth',
    defaultMessage: 'Selected: {name} (Valid JSON)',
    description: 'Confirmation under the ground truth file picker once the file is checked. {name} is the name of the file chosen, shown as it is.',
  },
  autoDetectFailed: {
    id: 'discovery.panel.autoDetectFailed',
    defaultMessage: 'Auto-detect failed: {message}',
    description: 'Error shown above the Discovery form when the Auto-detect sections button fails. {message} is the reason.',
  },
  advancedOptions: {
    id: 'discovery.panel.advancedOptions',
    defaultMessage: 'Advanced options',
    description: 'Header of the collapsed section of the Discovery form that holds the optional folder prefix.',
  },
  folderPrefixLabel: {
    id: 'discovery.panel.folderPrefixLabel',
    defaultMessage: 'Folder prefix',
    description: 'Label of the optional S3 folder prefix field of the Discovery form.',
  },
  folderPrefixDescription: {
    id: 'discovery.panel.folderPrefixDescription',
    defaultMessage: 'Optional S3 folder prefix (e.g., experiments/batch1)',
    description: 'Help text of the folder prefix field of the Discovery form. experiments/batch1 is an example folder path.',
  },
  folderPrefixPlaceholder: {
    id: 'discovery.panel.folderPrefixPlaceholder',
    defaultMessage: 'Leave empty for root folder',
    description: 'Placeholder of the folder prefix field of the Discovery form.',
  },
  startDiscoverySections: {
    id: 'discovery.panel.startDiscoverySections',
    defaultMessage: '{count, plural, one {Start Discovery (# section)} other {Start Discovery (# sections)}}',
    description:
      'Label of the Start Discovery button of the Discovery form when page ranges are defined. {count} is the number of page ranges (sections).',
  },
  startDiscovery: {
    id: 'discovery.panel.startDiscovery',
    defaultMessage: 'Start Discovery',
    description: 'Label of the button that uploads the document and starts the discovery on the Discovery form.',
  },
  uploadResults: {
    id: 'discovery.panel.uploadResults',
    defaultMessage: 'Upload Results',
    description: 'Heading of the list of uploaded files, under the Start Discovery button of the Discovery form.',
  },
  uploadTypeDocument: {
    id: 'discovery.panel.uploadTypeDocument',
    defaultMessage: 'document',
    description: 'Lower-case word naming the document file in a line of the Upload Results, such as "document: invoice.pdf Uploaded successfully".',
  },
  uploadTypeGroundTruth: {
    id: 'discovery.panel.uploadTypeGroundTruth',
    defaultMessage: 'ground truth',
    description: 'Lower-case word naming the ground truth file in a line of the Upload Results, such as "ground truth: invoice.json Uploaded successfully".',
  },
  uploadSucceeded: {
    id: 'discovery.panel.uploadSucceeded',
    defaultMessage: '{type}: {file} Uploaded successfully',
    description:
      'A line of the Upload Results: a file was uploaded. {type} is the word for the kind of file (document or ground truth); {file} is the file name, shown as it is.',
  },
  uploadFailed: {
    id: 'discovery.panel.uploadFailed',
    defaultMessage: '{type}: {file} Failed - {error}',
    description:
      'A line of the Upload Results: a file could not be uploaded. {type} is the word for the kind of file (document or ground truth); {file} is the file name, shown as it is; {error} is the reason.',
  },
  loadingJobs: {
    id: 'discovery.panel.loadingJobs',
    defaultMessage: 'Loading discovery jobs...',
    description: 'Loading text of the Discovery jobs table.',
  },
  filterPlaceholder: {
    id: 'discovery.panel.filterPlaceholder',
    defaultMessage: 'Find discovery jobs',
    description: 'Placeholder of the search box above the Discovery jobs table.',
  },
  emptyTitle: {
    id: 'discovery.panel.emptyTitle',
    defaultMessage: 'No discovery jobs found',
    description: 'Title of the empty state of the Discovery jobs table.',
  },
  emptyFiltered: {
    id: 'discovery.panel.emptyFiltered',
    defaultMessage: 'No jobs match the current filter.',
    description: 'Text of the empty state of the Discovery jobs table when a search text or time range hides every job.',
  },
  emptyNoJobs: {
    id: 'discovery.panel.emptyNoJobs',
    defaultMessage: 'Upload documents above to start discovery analysis.',
    description: 'Text of the empty state of the Discovery jobs table when there is no job at all.',
  },
  refreshJobs: {
    id: 'discovery.panel.refreshJobs',
    defaultMessage: 'Refresh discovery jobs',
    description: 'Accessible name of the icon button that reloads the Discovery jobs table.',
  },
  deleteJobs: {
    id: 'discovery.panel.deleteJobs',
    defaultMessage: 'Delete selected discovery jobs',
    description: 'Accessible name of the icon button that deletes the discovery jobs selected in the Discovery jobs table.',
  },
  jobsHeader: {
    id: 'discovery.panel.jobsHeader',
    defaultMessage: 'Discovery Jobs',
    description: 'Heading of the Discovery jobs table, followed by the number of jobs listed.',
  },
  preferencesTitle: {
    id: 'discovery.panel.preferencesTitle',
    defaultMessage: 'Preferences',
    description: 'Title of the table preferences dialog of the Discovery jobs table.',
  },
  confirm: {
    id: 'discovery.panel.confirm',
    defaultMessage: 'Confirm',
    description: 'Confirm button of the table preferences dialog of the Discovery jobs table.',
  },
  cancel: {
    id: 'discovery.panel.cancel',
    defaultMessage: 'Cancel',
    description: 'Cancel button of the table preferences dialog of the Discovery jobs table.',
  },
  pageSizeTitle: {
    id: 'discovery.panel.pageSizeTitle',
    defaultMessage: 'Page size',
    description: 'Title of the page size choice in the table preferences dialog of the Discovery jobs table.',
  },
  pageSizeOption: {
    id: 'discovery.panel.pageSizeOption',
    defaultMessage: '{count, plural, one {# job} other {# jobs}}',
    description: 'Page size option in the table preferences dialog of the Discovery jobs table. {count} is the number of jobs per page.',
  },
  visibleColumnsTitle: {
    id: 'discovery.panel.visibleColumnsTitle',
    defaultMessage: 'Visible columns',
    description: 'Title of the visible columns choice in the table preferences dialog of the Discovery jobs table.',
  },
  jobProperties: {
    id: 'discovery.panel.jobProperties',
    defaultMessage: 'Job properties',
    description: 'Name of the group of columns in the visible columns choice of the Discovery jobs table.',
  },
  createProfileInfo: {
    id: 'discovery.panel.createProfileInfo',
    defaultMessage:
      'Creates a new configuration profile that inherits its settings and document classes from the selected source profile. Discovered schema will then be saved to this new profile.',
    description: 'Explanation at the top of the Create profile dialog opened from the Discovery form.',
  },
});

/** The Discovery job statuses the table labels; any other value the server sends is shown as stored. */
const STATUS_MESSAGE_KEYS = {
  COMPLETED: 'statusCompleted',
  FAILED: 'statusFailed',
  IN_PROGRESS: 'statusInProgress',
  PENDING: 'statusPending',
  OPTIMIZATION_IN_PROGRESS: 'statusOptimizing',
  OPTIMIZATION_COMPLETED: 'statusOptimized',
  OPTIMIZATION_FAILED: 'statusOptimizationFailed',
} as const;

// Written to the browser console only when the server's error body cannot be read; never shown on screen.
const UNREADABLE_ERROR_RESPONSE = 'Could not read error response';

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface UploadStatusItem {
  file: string;
  type: 'document' | 'groundTruth';
  status: 'success' | 'error';
  objectKey?: string;
  error?: Said | string;
}

interface DiscoveryJob {
  jobId: string;
  documentKey?: string;
  groundTruthKey?: string;
  version?: string;
  status: string;
  createdAt?: string;
  updatedAt?: string;
  errorMessage?: string;
  discoveredClassName?: string;
  statusMessage?: string;
  pageRange?: string;
  multiInstanceHint?: string;
  // Policy Discovery warnings as JSON [{code, rule, text, message}]
  warnings?: string | null;
}

/**
 * Parse an ISO timestamp, normalizing timezone.
 * Backend timestamps may or may not have a Z suffix — treat all as UTC.
 */
const parseUtcTimestamp = (iso: string): number => {
  // If no timezone info at the end of the string, append Z to treat as UTC (Lambda runs in UTC)
  // Check for: trailing Z, or +HH:MM / -HH:MM offset at end
  const hasTimezone = /[Zz]$|[+-]\d{2}:\d{2}$|[+-]\d{4}$|[+-]\d{2}$/.test(iso);
  const normalized = hasTimezone ? iso : `${iso}Z`;
  return new Date(normalized).getTime();
};

/** Format elapsed time since a given ISO timestamp. Returns e.g. "0:45" or "2:15". */
const formatElapsed = (startIso: string | undefined): string => {
  if (!startIso) return '—';
  const start = parseUtcTimestamp(startIso);
  if (Number.isNaN(start)) return '—';
  const elapsed = Math.max(0, Math.floor((Date.now() - start) / 1000));
  const mins = Math.floor(elapsed / 60);
  const secs = elapsed % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
};

interface DiscoveryPanelProps {
  discoveryType?: 'classes' | 'rules';
}

/**
 * Determine whether classes-discovery-only controls (mode selector, ground
 * truth file input, page range selector) should be visible.
 *
 * Exported for unit testing — Policy Discovery (discoveryType='rules') hides
 * all three controls unconditionally because they don't apply to whole-
 * document rule extraction.
 */
export const shouldShowClassesDiscoveryControls = (discoveryType: 'classes' | 'rules' = 'classes'): boolean =>
  discoveryType !== 'rules';

const DiscoveryPanel = ({ discoveryType = 'classes' }: DiscoveryPanelProps = {}): React.JSX.Element => {
  const navigate = useNavigate();
  const intl = useIntl();
  const { settings } = useSettingsContext();
  const { versions, loading: versionsLoading, getVersionOptions, fetchVersions } = useConfigurationVersions();
  const { isAdmin, loading: roleLoading, sessionError } = useUserRole();
  // Who may create a profile: an Admin, or an Author within their scope (#2366).
  const createAbility = useProfileCreateAbility();
  // Nothing is offered or said until the role is known: an Admin whose role has not
  // loaded must neither see a non-Admin's short list nor be told to ask an Admin.
  const roleKnown = !roleLoading && !sessionError;
  // Only the profiles this user may save into; the server refuses the others.
  const profileOptions = roleKnown ? writableProfileOptions(getVersionOptions(), versions, isAdmin) : [];
  const noWritableProfile = roleKnown && !versionsLoading && versions.length > 0 && profileOptions.length === 0;
  const { formatDateTime, formatNumber } = useFormatters();
  const [documentFile, setDocumentFile] = useState<File | null>(null);
  const [groundTruthFile, setGroundTruthFile] = useState<File | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState<UploadStatusItem[]>([]);
  const [error, setError] = useState<Said | string | null>(null);
  const [prefix, setPrefix] = useState('');
  const [discoveryJobs, setDiscoveryJobs] = useState<DiscoveryJob[]>([]);
  const [isLoadingJobs, setIsLoadingJobs] = useState(false);
  const [isValidatingJson, setIsValidatingJson] = useState(false);
  // The chosen profile's name is kept, not its option: an option's label can be catalog text
  // ("production (Active)"), which must follow a language switch.
  const [selectedVersionName, setSelectedVersionName] = useState<string | null>(null);
  const selectedVersion: SelectProps.Option | null = selectedVersionName
    ? (profileOptions.find((option) => option.value === selectedVersionName) ?? { label: selectedVersionName, value: selectedVersionName })
    : null;
  // Save mode: 'augment' (default) adds to the profile's existing schema;
  // 'replace' clears it first so discovery rebuilds the schema from scratch.
  const [saveMode, setSaveMode] = useState<'augment' | 'replace'>('augment');
  const replaceOnActive = isReplaceOnActive(saveMode, selectedVersion?.value, versions);
  // Policy Discovery only: uploads naming the same group append to one policy class.
  const [policyGroup, setPolicyGroup] = useState('');
  const policyGroupError = discoveryType === 'rules' ? policyGroupProblem(policyGroup) : null;
  const groupWithReplace = discoveryType === 'rules' && isGroupWithReplace(policyGroup, saveMode);
  // How the upload changes an existing group: add, replace its rules, or supersede chosen rules.
  const groupChange = usePolicyGroupChange({ enabled: discoveryType === 'rules', version: selectedVersion?.value, policyGroup });
  const [showCreateVersionModal, setShowCreateVersionModal] = useState(false);
  const [, setTick] = useState(0); // Force re-render for elapsed time
  const tickRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const [filterText, setFilterText] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const PAGE_SIZE = 10;
  const TIME_RANGE_OPTIONS = timeRangeOptions(intl);
  // The value is kept, not the option, so the label follows the UI's language.
  const [selectedTimeRangeValue, setSelectedTimeRangeValue] = useState<string>(DEFAULT_TIME_RANGE);
  const selectedTimeRange =
    TIME_RANGE_OPTIONS.find((option) => option.value === selectedTimeRangeValue) ??
    TIME_RANGE_OPTIONS.find((option) => option.value === DEFAULT_TIME_RANGE)!;
  const [sortingColumn, setSortingColumn] = useState<{ sortingField: string }>({ sortingField: 'createdAt' });
  const [sortingDescending, setSortingDescending] = useState(true);
  const [selectedJobs, setSelectedJobs] = useState<DiscoveryJob[]>([]);
  const [isDeleting, setIsDeleting] = useState(false);
  const [pageRanges, setPageRanges] = useState<PageRange[]>([]);
  const [uploadPhase, setUploadPhase] = useState<Said | null>(null);
  const [discoveryMode, setDiscoveryMode] = useState<string>('single');
  const [isAutoDetecting, setIsAutoDetecting] = useState(false);
  const [autoDetectDocKey, setAutoDetectDocKey] = useState<string | null>(null);
  const isPdf = documentFile?.name.toLowerCase().endsWith('.pdf') ?? false;
  const [tablePreferences, setTablePreferences] = useState({
    pageSize: PAGE_SIZE,
    visibleContent: ['documentKey', 'version', 'status', 'createdAt', 'elapsed', 'result'],
  });

  // Set default to the active version (or the first writable one) when versions load.
  // A non-Admin's selection is dropped when a later refresh of the profile list no
  // longer offers it (the profile became Admin-only, say, or was deleted); an
  // Admin's is kept, since a profile they just created is selected before the list
  // holding it has re-rendered.
  useEffect(() => {
    // The default is chosen once the role is known, so an Admin is not given a
    // non-Admin's default while their role loads.
    if (!roleKnown) return;
    if (!isAdmin && selectedVersionName && !profileOptions.some((option) => option.value === selectedVersionName)) {
      setSelectedVersionName(null);
      return;
    }
    if (versions.length > 0 && !selectedVersionName) {
      const versionOptions = profileOptions;
      const activeVersion = versions.find((version) => version.isActive);
      if (activeVersion) {
        const activeVersionOption = versionOptions.find((option) => option.value === activeVersion.versionName);
        if (activeVersionOption) {
          setSelectedVersionName(activeVersionOption.value ?? null);
          return;
        }
      }
      // Fallback: select first available (scoped) version
      if (versionOptions.length > 0) {
        setSelectedVersionName(versionOptions[0].value ?? null);
      }
    }
  }, [versions, selectedVersionName, profileOptions, isAdmin, roleKnown]);

  // Debounced status update to prevent rapid DOM changes
  const debouncedSetUploadStatus = useCallback((statusArray: UploadStatusItem[]) => {
    setTimeout(() => {
      setUploadStatus([...statusArray]);
    }, 50);
  }, []);

  // `silent` skips the loading spinner so the 5s status poll doesn't flicker
  // the table / refresh button on every tick.
  const loadDiscoveryJobs = async (silent = false) => {
    if (!silent) setIsLoadingJobs(true);
    try {
      const response = await client.graphql({ query: listDiscoveryJobs });
      type ListJobsResp = Record<string, Record<string, Record<string, DiscoveryJob[]>>>;
      const allJobs = (response as unknown as ListJobsResp).data.listDiscoveryJobs?.DiscoveryJobs || [];
      // Filter out multi-document jobs — those belong to the MultiDocDiscoveryPanel
      const singleDocJobs = allJobs.filter((j: any) => j.jobType !== 'multi-document');
      setDiscoveryJobs(singleDocJobs);
    } catch (err) {
      console.error('Error loading discovery jobs:', err);
      if (!silent) setError(say(messages.loadJobsFailed, { message: saidOfError(err) }));
    } finally {
      if (!silent) setIsLoadingJobs(false);
    }
  };

  // Suppress ResizeObserver errors
  useEffect(() => {
    const originalError = console.error;
    const originalWindowError = window.onerror;

    console.error = (...args) => {
      if (args[0]?.includes?.('ResizeObserver loop completed with undelivered notifications')) {
        return;
      }
      originalError.apply(console, args);
    };

    window.onerror = (message, source, lineno, colno, errorObj) => {
      if (typeof message === 'string' && message?.includes?.('ResizeObserver loop completed with undelivered notifications')) {
        return true;
      }
      if (originalWindowError) {
        return originalWindowError(message, source, lineno, colno, errorObj);
      }
      return false;
    };

    const handleUnhandledRejection = (event: PromiseRejectionEvent) => {
      if (event.reason?.message?.includes?.('ResizeObserver loop completed with undelivered notifications')) {
        event.preventDefault();
      }
    };

    window.addEventListener('unhandledrejection', handleUnhandledRejection);

    return () => {
      console.error = originalError;
      window.onerror = originalWindowError;
      window.removeEventListener('unhandledrejection', handleUnhandledRejection);
    };
  }, []);

  // Load discovery jobs on component mount
  useEffect(() => {
    loadDiscoveryJobs();
  }, []);

  // Poll for status updates + refresh the elapsed-time display while any job is
  // active. Real-time GraphQL subscriptions were removed with AppSync (the REST
  // transport has no push channel), so polling is the only way active jobs
  // advance past PENDING here.
  useEffect(() => {
    const hasActiveJobs = discoveryJobs.some((j) => j.status === 'PENDING' || j.status === 'IN_PROGRESS' || j.status === 'OPTIMIZATION_IN_PROGRESS');
    if (hasActiveJobs && !tickRef.current) {
      tickRef.current = setInterval(() => {
        setTick((t) => t + 1);
        loadDiscoveryJobs(true);
      }, 5000);
    } else if (!hasActiveJobs && tickRef.current) {
      clearInterval(tickRef.current);
      tickRef.current = null;
    }
    return () => {
      if (tickRef.current) {
        clearInterval(tickRef.current);
        tickRef.current = null;
      }
    };
  }, [discoveryJobs]);


  if (!settings.DiscoveryBucket) {
    return (
      <Container
        header={
          <Header variant="h2">
            <FormattedMessage {...messages.title} />
          </Header>
        }
      >
        <Alert type="error">
          <FormattedMessage {...messages.bucketMissing} />
        </Alert>
      </Container>
    );
  }

  const handleDocumentFileChange = (e: React.ChangeEvent<HTMLInputElement>): void => {
    const file = e.target.files?.[0] || null;
    setDocumentFile(file);
    setPageRanges([]); // Reset page ranges when document changes
    setAutoDetectDocKey(null); // Clear cached S3 key so auto-detect re-uploads the new document
    setUploadStatus([]);
    setError(null);
  };

  const handleGroundTruthFileChange = (e: React.ChangeEvent<HTMLInputElement>): void => {
    const file = e.target.files?.[0];
    if (!file) {
      setGroundTruthFile(null);
      setUploadStatus([]);
      setError(null);
      setIsValidatingJson(false);
      return;
    }

    if (!file.name.toLowerCase().endsWith('.json')) {
      setError(say(messages.groundTruthNotJson));
      setIsValidatingJson(false);
      return;
    }

    setIsValidatingJson(true);
    setError(null);

    const reader = new FileReader();
    reader.onload = (event: ProgressEvent<FileReader>) => {
      try {
        const content = event.target?.result as string;

        if (!content || content.trim().length === 0) {
          setError(say(messages.groundTruthEmpty));
          setGroundTruthFile(null);
          setIsValidatingJson(false);
          e.target.value = '';
          return;
        }

        JSON.parse(content);
        setGroundTruthFile(file);
        setUploadStatus([]);
        setError(null);
        setIsValidatingJson(false);
      } catch (jsonError) {
        // Worded when drawn, from the parser's own message, so a language switch rewords it.
        const parseError = jsonError as { message?: string; toString: () => string };
        setError(say(messages.groundTruthInvalid, { message: (shown) => getJsonValidationError(parseError, shown) }));
        setGroundTruthFile(null);
        setIsValidatingJson(false);
        e.target.value = '';
      }
    };

    reader.onerror = () => {
      setError(say(messages.groundTruthReadFailed));
      setGroundTruthFile(null);
      setIsValidatingJson(false);
      e.target.value = '';
    };

    reader.readAsText(file);
  };

  const handlePrefixChange = ({ detail }: { detail: { value: string } }): void => {
    setPrefix(detail.value);
  };

  const uploadFileToS3 = async (
    file: File, presignedUrl: string, objectKey: string, fileType: UploadStatusItem['type'], statusArray: UploadStatusItem[],
  ): Promise<void> => {
    try {
      const presignedPostData = JSON.parse(presignedUrl);

      const formData = new FormData();
      Object.entries(presignedPostData.fields).forEach(([key, value]) => {
        formData.append(key, value as string);
      });
      formData.append('file', file);

      const uploadResponse = await fetch(presignedPostData.url, {
        method: 'POST',
        body: formData,
      });

      if (!uploadResponse.ok) {
        const errorText = await uploadResponse.text().catch(() => UNREADABLE_ERROR_RESPONSE);
        console.error(`Upload failed: ${errorText}`);
        throw new UiError(messages.uploadHttpError, { status: uploadResponse.status });
      }

      statusArray.push({
        file: file.name,
        type: fileType,
        status: 'success',
        objectKey,
      });
    } catch (err) {
      console.error(`Error uploading ${fileType} ${file.name}:`, err);
      statusArray.push({
        file: file.name,
        type: fileType,
        status: 'error',
        error: saidOfError(err),
      });
    }

    debouncedSetUploadStatus(statusArray);
  };

  const uploadFiles = async () => {
    if (!documentFile) {
      setError(say(messages.selectDocument));
      return;
    }
    if (selectedVersion?.value === 'default') {
      setError(say(messages.defaultReadOnly));
      return;
    }
    if (replaceOnActive) {
      setError(say(replaceGuardMessages.replaceOnActive));
      return;
    }
    if (policyGroupError || groupWithReplace || groupChange.problem) {
      return;
    }

    setIsUploading(true);
    setUploadStatus([]);
    setUploadPhase(null);
    setError(null);

    const newUploadStatus: UploadStatusItem[] = [];

    try {
      let groundTruthFileName = null;
      if (groundTruthFile) {
        groundTruthFileName = groundTruthFile.name;
      }

      // Convert page ranges to string format for the GraphQL mutation (e.g., ["1-3", "4-6"])
      const pageRangeStrings = pageRanges.length > 0
        ? pageRanges.map((r) => `${r.start}-${r.end}`)
        : undefined;

      // Convert page labels (parallel array to pageRanges) — only non-empty labels
      const pageLabelStrings = pageRanges.length > 0
        ? pageRanges.map((r) => r.label || '')
        : undefined;

      // Phase 1: Create discovery jobs
      setUploadPhase(
        pageRangeStrings
          ? say(messages.creatingJobs, { count: pageRangeStrings.length })
          : say(messages.creatingJob),
      );

      const documentResponse = await client.graphql({
        query: uploadDiscoveryDocument,
        variables: {
          fileName: documentFile.name,
          contentType: documentFile.type,
          prefix: prefix || '',
          bucket: settings.DiscoveryBucket as string,
          groundTruthFileName: groundTruthFileName || '',
          version: selectedVersion?.value,
          pageRanges: pageRangeStrings,
          pageLabels: pageLabelStrings,
          discoveryType,
          saveMode,
          ...uploadGroupVariables(discoveryType, policyGroup, groupChange.variables),
        },
      });

      const uploadResult = documentResponse.data.uploadDiscoveryDocument;
      const docPresignedUrl = uploadResult.presignedUrl;
      const docObjectKey = uploadResult.objectKey;
      const docUsePost = uploadResult.usePostMethod?.toLowerCase() === 'true';
      const docGroundTruthObjectKey = uploadResult.groundTruthObjectKey;
      const docGroundTruthPresignedUrl = uploadResult.groundTruthPresignedUrl;

      if (!docUsePost) {
        throw new UiError(messages.putNotSupported);
      }

      // Phase 2: Upload document to S3
      // The number is kept and formatted when drawn, so a language switch during the upload reformats it.
      const fileSizeMB = documentFile.size / (1024 * 1024);
      setUploadPhase(say(messages.uploadingDocument, { size: (shown) => formatFixedIn(fileSizeMB, shown.locale as Locale, 1) }));

      await uploadFileToS3(documentFile, docPresignedUrl, docObjectKey, 'document', newUploadStatus);

      if (groundTruthFile) {
        setUploadPhase(say(messages.uploadingGroundTruth));
        await uploadFileToS3(
          groundTruthFile,
          docGroundTruthPresignedUrl ?? '',
          docGroundTruthObjectKey ?? '',
          'groundTruth',
          newUploadStatus,
        );
      }

      // Phase 3: Refresh job list
      setUploadPhase(say(messages.refreshingJobs));
      await loadDiscoveryJobs();
      setUploadPhase(null);
      // A replace or supersede is one decision about one upload; the next upload starts from Add.
      groupChange.setMode('append');
      groupChange.setSupersededRules([]);
      groupChange.refresh();
    } catch (err) {
      console.error('Error in overall upload process:', err);
      setError(say(messages.uploadProcessFailed, { message: saidOfError(err) }));
      setUploadPhase(null);
    } finally {
      setIsUploading(false);
    }
  };

  const handleDeleteSelectedJobs = async () => {
    if (selectedJobs.length === 0) return;
    setIsDeleting(true);
    setError(null);
    try {
      // Settled one by one: a job that is still running is refused, and the others
      // in the selection are deleted regardless.
      const outcomes = await Promise.allSettled(
        selectedJobs.map((job) =>
          client.graphql({ query: deleteDiscoveryJob, variables: { jobId: job.jobId } })
        )
      );
      setSelectedJobs(selectedJobs.filter((_, i) => outcomes[i].status === 'rejected'));
      await loadDiscoveryJobs();
      const refused = outcomes.find((outcome): outcome is PromiseRejectedResult => outcome.status === 'rejected');
      if (refused) throw refused.reason;
    } catch (err) {
      console.error('Error deleting discovery jobs:', err);
      setError(say(messages.deleteFailed, { message: saidOfError(err) }));
    } finally {
      setIsDeleting(false);
    }
  };

  /** The status as the table shows it: its label in the UI's language, or the stored value when the page has none. */
  const statusLabel = (status: string): string =>
    Object.hasOwn(STATUS_MESSAGE_KEYS, status)
      ? intl.formatMessage(messages[STATUS_MESSAGE_KEYS[status as keyof typeof STATUS_MESSAGE_KEYS]])
      : status;

  const uploadTypeLabel = (type: UploadStatusItem['type']): string =>
    intl.formatMessage(type === 'document' ? messages.uploadTypeDocument : messages.uploadTypeGroundTruth);

  const getStatusIcon = (status: string): React.JSX.Element => {
    switch (status) {
      case 'COMPLETED':
      case 'OPTIMIZATION_COMPLETED':
        return <StatusIndicator type="success">{statusLabel(status)}</StatusIndicator>;
      case 'FAILED':
      case 'OPTIMIZATION_FAILED':
        return <StatusIndicator type="error">{statusLabel(status)}</StatusIndicator>;
      case 'IN_PROGRESS':
      case 'OPTIMIZATION_IN_PROGRESS':
        return <StatusIndicator type="in-progress">{statusLabel(status)}</StatusIndicator>;
      case 'PENDING':
        return <StatusIndicator type="pending">{statusLabel(status)}</StatusIndicator>;
      default:
        return <StatusIndicator type="info">{status}</StatusIndicator>;
    }
  };

  /** A completed Policy Discovery job's warnings, as a count; null when it has none. */
  const renderWarningCount = (item: DiscoveryJob): React.JSX.Element | null => {
    const count = parseDiscoveryWarnings(item.warnings).length;
    return count > 0 ? (
      <StatusIndicator type="warning">{intl.formatMessage(discoveryWarningMessages.count, { count })}</StatusIndicator>
    ) : null;
  };

  /** Render the Result / Details column — the key UX improvement. */
  const renderResultCell = (item: DiscoveryJob): React.JSX.Element => {
    // SUCCESS: show discovered class name prominently
    if (item.status === 'COMPLETED' && item.discoveredClassName) {
      const hint = parseMultiInstanceHint(item.multiInstanceHint);
      return (
        <SpaceBetween direction="horizontal" size="xs">
          <Badge color="green">{item.discoveredClassName}</Badge>
          {hint && <Badge color="blue">{intl.formatMessage(messages.recordsInSample, { count: hint.instance_count })}</Badge>}
          {renderWarningCount(item)}
        </SpaceBetween>
      );
    }

    // Optimization completed: show class name + optimization result
    if (item.status === 'OPTIMIZATION_COMPLETED' && item.discoveredClassName) {
      const optHint = parseMultiInstanceHint(item.multiInstanceHint);
      return (
        <Box>
          <SpaceBetween direction="horizontal" size="xs">
            <Badge color="green">{item.discoveredClassName}</Badge>
            {optHint && <Badge color="blue">{intl.formatMessage(messages.recordsInSample, { count: optHint.instance_count })}</Badge>}
          </SpaceBetween>
          <Box fontSize="body-s" color="text-body-secondary" margin={{ top: 'xxs' }}>
            {item.statusMessage ? describeServerText(item.statusMessage, intl) : intl.formatMessage(messages.optimizationCompleted)}
          </Box>
        </Box>
      );
    }

    // Optimization completed without class name
    if (item.status === 'OPTIMIZATION_COMPLETED') {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          {item.statusMessage ? describeServerText(item.statusMessage, intl) : intl.formatMessage(messages.optimizationCompleted)}
        </Box>
      );
    }

    // COMPLETED but no class name (backward compatibility with old jobs)
    if (item.status === 'COMPLETED') {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          {item.statusMessage ? describeServerText(item.statusMessage, intl) : intl.formatMessage(messages.discoveryCompleted)}
        </Box>
      );
    }

    // FAILED: show error message prominently
    if (item.status === 'FAILED' || item.status === 'OPTIMIZATION_FAILED') {
      const errorMsg = describeServerText(item.errorMessage || item.statusMessage || '', intl) || intl.formatMessage(messages.unknownError);
      return (
        <ExpandableSection
          variant="footer"
          headerText={intl.formatMessage(messages.showErrorDetails)}
          defaultExpanded={false}
        >
          <Box fontSize="body-s" color="text-status-error">
            {errorMsg}
          </Box>
        </ExpandableSection>
      );
    }

    // Optimization in progress: show status message
    if (item.status === 'OPTIMIZATION_IN_PROGRESS') {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <StatusIndicator type="in-progress">{item.statusMessage ? describeServerText(item.statusMessage, intl) : intl.formatMessage(messages.optimizingBlueprint)}</StatusIndicator>
        </Box>
      );
    }

    // IN_PROGRESS or PENDING: show live status message
    if (item.statusMessage) {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <StatusIndicator type="in-progress">{describeServerText(item.statusMessage, intl)}</StatusIndicator>
        </Box>
      );
    }

    // Default for PENDING with no message yet
    if (item.status === 'PENDING') {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.waitingInQueue} />
        </Box>
      );
    }

    return <span>—</span>;
  };

  /** Extract the original filename from the document key, stripping the timestamp prefix added by the upload resolver. */
  const getOriginalFileName = (documentKey: string | undefined): string => {
    if (!documentKey) return '—';
    // Key format: "document/20260316_204035_OriginalName.pdf" or "prefix/document/20260316_204035_OriginalName.pdf"
    const fileName = documentKey.split('/').pop() || documentKey;
    // Strip leading YYYYMMDD_HHMMSS_ prefix if present
    const stripped = fileName.replace(/^\d{8}_\d{6}_/, '');
    return stripped || fileName;
  };

  // Sort jobs by the selected column, text in the UI's language
  const sortedJobs = sortJobs(discoveryJobs, sortingColumn.sortingField, sortingDescending, intl.locale, [], {
    status: (job) => statusLabel(job.status),
  });

  // Compute time range cutoff
  const timeRangeCutoff = selectedTimeRange.value === 'all'
    ? 0
    : Date.now() - (Number(selectedTimeRange.value) * 60 * 60 * 1000);

  const filteredJobs = sortedJobs.filter((job) => {
    // Time range filter
    if (timeRangeCutoff > 0 && job.createdAt) {
      const jobTime = parseUtcTimestamp(job.createdAt);
      if (!Number.isNaN(jobTime) && jobTime < timeRangeCutoff) return false;
    }
    // Text filter
    if (filterText) {
      const search = filterText.toLowerCase();
      const docName = getOriginalFileName(job.documentKey).toLowerCase();
      const matchesText = (
        docName.includes(search) ||
        (job.version || '').toLowerCase().includes(search) ||
        (job.status || '').toLowerCase().includes(search) ||
        statusLabel(job.status || '').toLowerCase().includes(search) ||
        (job.discoveredClassName || '').toLowerCase().includes(search) ||
        (job.errorMessage || '').toLowerCase().includes(search) ||
        describeServerText(job.errorMessage || '', intl).toLowerCase().includes(search)
      );
      if (!matchesText) return false;
    }
    return true;
  });

  // Paginate
  const totalPages = Math.max(1, Math.ceil(filteredJobs.length / PAGE_SIZE));
  const paginatedJobs = filteredJobs.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);

  const discoveryJobsColumns = [
    {
      id: 'documentKey',
      header: intl.formatMessage(messages.columnDocument),
      cell: (item: DiscoveryJob) => {
        const name = getOriginalFileName(item.documentKey);
        const content = item.pageRange ? (
          <span>
            {name} <Badge color="blue">{intl.formatMessage(messages.pageRangeBadge, { range: item.pageRange })}</Badge>
          </span>
        ) : (
          name
        );
        return (
          <Link onFollow={() => navigate(`${DISCOVERY_JOB_PATH}/${item.jobId}`)}>
            {content}
          </Link>
        );
      },
      sortingField: 'documentKey',
    },
    {
      id: 'version',
      header: intl.formatMessage(messages.columnConfigProfile),
      cell: (item: DiscoveryJob) => formatConfigVersionLink(item.version, versions as unknown as ConfigVersion[]),
      // 205 rather than 140: the fr-CA header « Profil de configuration » is 157 px wide at the
      // default font and a header cell keeps 40 px for its padding and sort icon, so 140 cut it
      // to « Profil de con… » (measured in the browser). 157 + 40 = 197, plus a few to spare.
      width: 205,
    },
    {
      id: 'status',
      header: intl.formatMessage(messages.columnStatus),
      cell: (item: DiscoveryJob) => getStatusIcon(item.status),
      sortingField: 'status',
      // 215 rather than 140: the widest fr-CA status, « Échec de l’optimisation », is 169 px wide with
      // its icon at the default font and a cell keeps 40 px for its padding, so 140 cut it (and
      // « Optimisation en cours », and the English "Optimization Failed"; measured in the browser).
      width: 215,
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(messages.columnCreated),
      cell: (item: DiscoveryJob) => {
        if (!item.createdAt) return '—';
        try {
          return formatDateTime(new Date(item.createdAt), {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
          });
        } catch {
          return item.createdAt;
        }
      },
      sortingField: 'createdAt',
      width: 150,
    },
    {
      id: 'elapsed',
      header: intl.formatMessage(messages.columnDuration),
      cell: (item: DiscoveryJob) => {
        if (item.status === 'COMPLETED' || item.status === 'FAILED' || item.status === 'OPTIMIZATION_COMPLETED' || item.status === 'OPTIMIZATION_FAILED') {
          // Show total duration: from createdAt to updatedAt
          if (item.createdAt && item.updatedAt) {
            const start = parseUtcTimestamp(item.createdAt);
            const end = parseUtcTimestamp(item.updatedAt);
            if (!Number.isNaN(start) && !Number.isNaN(end)) {
              const elapsed = Math.max(0, Math.floor((end - start) / 1000));
              const mins = Math.floor(elapsed / 60);
              const secs = elapsed % 60;
              return `${mins}:${secs.toString().padStart(2, '0')}`;
            }
          }
          return '—';
        }
        // Show live elapsed time for active jobs
        return formatElapsed(item.createdAt);
      },
      width: 90,
    },
    {
      id: 'result',
      header: intl.formatMessage(messages.columnResult),
      cell: (item: DiscoveryJob) => renderResultCell(item),
      minWidth: 250,
    },
    {
      id: 'jobId',
      header: intl.formatMessage(messages.columnJobId),
      cell: (item: DiscoveryJob) => (
        <Box fontSize="body-s" color="text-body-secondary">{item.jobId.substring(0, 12)}...</Box>
      ),
      // 195 rather than 140: the fr-CA header « Identifiant du travail » is 146 px wide at the
      // default font and a header cell keeps 40 px for its padding, so 140 cut it (measured in
      // the browser with the column shown). 146 + 40 = 186, plus a few to spare.
      width: 195,
    },
  ];

  return (
    <SpaceBetween size="l">
      <Container
        header={
          <Header variant="h2">
            <FormattedMessage {...messages.title} />
          </Header>
        }
      >
        <Alert type="warning" header={intl.formatMessage(messages.importantNoticeHeader)}>
          <FormattedMessage {...messages.importantNotice} />
        </Alert>

        {error && (
          <Alert type="error" dismissible onDismiss={() => setError(null)}>
            {formatSaid(intl, error)}
          </Alert>
        )}

        <SpaceBetween size="l">
          <TextContent>
            <p>
              <FormattedMessage {...messages.intro} />
            </p>
          </TextContent>

          <FormField
            label={intl.formatMessage(messages.profileLabel)}
            description={
              isAdmin
                ? intl.formatMessage(messages.profileDescriptionAdmin)
                : intl.formatMessage(writableProfileMessages.pickerDescription)
            }
          >
            <SpaceBetween size="xs" direction="horizontal" alignItems="end">
              <Select
                selectedOption={selectedVersion}
                onChange={({ detail }) => setSelectedVersionName(detail.selectedOption.value ?? null)}
                options={profileOptions}
                placeholder={
                  noWritableProfile
                    ? intl.formatMessage(writableProfileMessages.noneWritablePlaceholder)
                    : versions.length === 0
                      ? intl.formatMessage(messages.profilesLoading)
                      : intl.formatMessage(messages.profilePlaceholder)
                }
                disabled={isUploading || versionsLoading || profileOptions.length === 0}
                loadingText={intl.formatMessage(messages.profilesLoading)}
              />
              {createAbility.offered && (
                <Button
                  iconName="add-plus"
                  onClick={() => setShowCreateVersionModal(true)}
                  disabled={isUploading || !createAbility.enabled}
                  disabledReason={createAbility.disabledReason}
                >
                  <FormattedMessage {...messages.createProfile} />
                </Button>
              )}
            </SpaceBetween>
          </FormField>

          {noWritableProfile && (
            <Alert type="info" header={intl.formatMessage(writableProfileMessages.noneWritableHeader)}>
              {intl.formatMessage(writableProfileMessages.noneWritable)}
            </Alert>
          )}

          {selectedVersion?.value === 'default' && (
            <Alert type="warning">
              <FormattedMessage {...messages.defaultProfileReadOnly} values={{ strong: bold }} />
            </Alert>
          )}

          <FormField
            label={intl.formatMessage(messages.saveModeLabel)}
            description={intl.formatMessage(messages.saveModeDescription)}
          >
            <RadioGroup
              value={saveMode}
              onChange={({ detail }) => setSaveMode(detail.value as 'augment' | 'replace')}
              items={[
                {
                  value: 'augment',
                  label: intl.formatMessage(messages.saveModeAdd),
                  description: intl.formatMessage(messages.saveModeAddDescription),
                },
                {
                  value: 'replace',
                  label: intl.formatMessage(messages.saveModeReplace),
                  description: intl.formatMessage(messages.saveModeReplaceDescription),
                },
              ]}
            />
          </FormField>

          {replaceOnActive && <Alert type="error">{intl.formatMessage(replaceGuardMessages.replaceOnActive)}</Alert>}
          {saveMode === 'replace' && selectedVersion && !replaceOnActive && (
            <Alert type="warning">
              <FormattedMessage {...messages.replaceWarning} values={{ profile: selectedVersion.value ?? '', strong: bold }} />
            </Alert>
          )}

          {discoveryType === 'rules' && <PolicyGroupField value={policyGroup} onChange={setPolicyGroup} disabled={isUploading} />}
          {groupWithReplace && <Alert type="error">{intl.formatMessage(policyGroupMessages.replaceWithGroup)}</Alert>}
          {discoveryType === 'rules' && normalizePolicyGroup(policyGroup) && !policyGroupError && !groupWithReplace && (
            <PolicyGroupChangeField
              lookup={groupChange.lookup}
              loading={groupChange.loading}
              loadError={groupChange.loadError}
              mode={groupChange.mode}
              onModeChange={groupChange.setMode}
              supersededRules={groupChange.supersededRules}
              onSupersededRulesChange={groupChange.setSupersededRules}
              disabled={isUploading}
            />
          )}

          <ColumnLayout columns={2}>
            <FormField label={intl.formatMessage(messages.documentFileLabel)} description={intl.formatMessage(messages.documentFileDescription)}>
              <input
                type="file"
                onChange={handleDocumentFileChange}
                disabled={isUploading}
                accept={SUPPORTED_DISCOVERY_EXTENSIONS}
              />
              {documentFile && (
                <Box margin={{ top: 'xs' }}>
                  <StatusIndicator type="success">{intl.formatMessage(messages.selectedFile, { name: documentFile.name })}</StatusIndicator>
                </Box>
              )}
            </FormField>
            <div />
          </ColumnLayout>

          {/* Discovery Mode selector — only shown for PDFs in classes (not rules/policy) mode */}
          {isPdf && documentFile && shouldShowClassesDiscoveryControls(discoveryType) && (
            <FormField label={intl.formatMessage(messages.discoveryModeLabel)}>
              <Tiles
                value={discoveryMode}
                onChange={({ detail }) => {
                  setDiscoveryMode(detail.value);
                  // Clear mode-specific state when switching
                  if (detail.value === 'single') {
                    setPageRanges([]);
                  } else {
                    setGroundTruthFile(null);
                  }
                }}
                columns={2}
                items={[
                  {
                    value: 'single',
                    label: intl.formatMessage(messages.modeSingle),
                    description: intl.formatMessage(messages.modeSingleDescription),
                  },
                  {
                    value: 'multi',
                    label: intl.formatMessage(messages.modeMulti),
                    description: intl.formatMessage(messages.modeMultiDescription),
                  },
                ]}
              />
            </FormField>
          )}

          {/* Single-class mode: Ground Truth file input — only shown after document is selected (not for policy/rules) */}
          {documentFile && (discoveryMode === 'single' || !isPdf) && shouldShowClassesDiscoveryControls(discoveryType) && (
            <FormField label={intl.formatMessage(messages.groundTruthLabel)} description={intl.formatMessage(messages.groundTruthDescription)}>
              <input
                type="file"
                onChange={handleGroundTruthFileChange}
                disabled={isUploading || isValidatingJson}
                accept=".json"
              />
              {isValidatingJson && (
                <Box margin={{ top: 'xs' }}>
                  <StatusIndicator type="in-progress">{intl.formatMessage(messages.validatingJson)}</StatusIndicator>
                </Box>
              )}
              {groundTruthFile && !isValidatingJson && (
                <Box margin={{ top: 'xs' }}>
                  <StatusIndicator type="success">{intl.formatMessage(messages.selectedGroundTruth, { name: groundTruthFile.name })}</StatusIndicator>
                </Box>
              )}
            </FormField>
          )}

          {/* Multi-section mode: Page Range Selector */}
          {discoveryMode === 'multi' && isPdf && documentFile && shouldShowClassesDiscoveryControls(discoveryType) && (
            <PdfPageSelector
              file={documentFile}
              pageRanges={pageRanges}
              onPageRangesChange={setPageRanges}
              disabled={isUploading}
              isAutoDetecting={isAutoDetecting}
              onAutoDetect={async () => {
                if (!documentFile) return;
                setIsAutoDetecting(true);
                setError(null);
                try {
                  // Step 1: Upload file to S3 if not already uploaded
                  let docKey = autoDetectDocKey;
                  if (!docKey) {
                    const uploadResp = await client.graphql({
                      query: uploadDiscoveryDocument,
                      variables: {
                        fileName: documentFile.name,
                        contentType: documentFile.type,
                        prefix: prefix || '',
                        bucket: settings.DiscoveryBucket as string,
                        groundTruthFileName: '',
                        version: selectedVersion?.value,
                        skipJobCreation: true, // Only need presigned URL — don't create discovery jobs
                      },
                    });
                    const uploadResult = uploadResp.data.uploadDiscoveryDocument;
                    docKey = uploadResult.objectKey;
                    // Upload to S3
                    const presignedPostData = JSON.parse(uploadResult.presignedUrl);
                    const formData = new FormData();
                    Object.entries(presignedPostData.fields).forEach(([k, v]) => formData.append(k, v as string));
                    formData.append('file', documentFile);
                    await fetch(presignedPostData.url, { method: 'POST', body: formData });
                    setAutoDetectDocKey(docKey);
                  }

                  // Step 2: Call auto-detect sections
                  const detectResp = await client.graphql({
                    query: autoDetectSections,
                    variables: {
                      documentKey: docKey,
                      bucket: settings.DiscoveryBucket as string,
                      version: selectedVersion?.value,
                    },
                  });
                  const sectionsJson = (detectResp as { data: { autoDetectSections: string } }).data.autoDetectSections;
                  const sections = JSON.parse(sectionsJson) as Array<{ start: number; end: number; type?: string }>;

                  // Step 3: Convert to page ranges with labels from LLM
                  const detectedRanges: PageRange[] = sections.map((s) => ({
                    start: s.start,
                    end: s.end,
                    label: s.type || '',
                  }));
                  setPageRanges(detectedRanges);
                  console.log('Auto-detected sections:', sections);
                } catch (err) {
                  console.error('Auto-detect sections failed:', err);
                  setError(say(messages.autoDetectFailed, { message: saidOfError(err) }));
                } finally {
                  setIsAutoDetecting(false);
                }
              }}
            />
          )}

          {/* Advanced options */}
          <ExpandableSection headerText={intl.formatMessage(messages.advancedOptions)} variant="footer" defaultExpanded={false}>
            <FormField label={intl.formatMessage(messages.folderPrefixLabel)} description={intl.formatMessage(messages.folderPrefixDescription)}>
              <Input
                value={prefix}
                onChange={handlePrefixChange}
                placeholder={intl.formatMessage(messages.folderPrefixPlaceholder)}
                disabled={isUploading}
              />
            </FormField>
          </ExpandableSection>

          <SpaceBetween size="xs" direction="horizontal" alignItems="center">
            <Button
              variant="primary"
              onClick={uploadFiles}
              loading={isUploading}
              disabled={
                !documentFile ||
                !selectedVersion ||
                selectedVersion.value === 'default' ||
                replaceOnActive ||
                !!policyGroupError ||
                groupWithReplace ||
                !!groupChange.problem ||
                isUploading ||
                isValidatingJson
              }
            >
              {pageRanges.length > 0
                ? intl.formatMessage(messages.startDiscoverySections, { count: pageRanges.length })
                : intl.formatMessage(messages.startDiscovery)}
            </Button>
            {isUploading && uploadPhase && (
              <StatusIndicator type="in-progress">{formatSaid(intl, uploadPhase)}</StatusIndicator>
            )}
          </SpaceBetween>

          {uploadStatus.length > 0 && (
            <Container
              header={
                <Header variant="h3">
                  <FormattedMessage {...messages.uploadResults} />
                </Header>
              }
            >
              <SpaceBetween size="s">
                {uploadStatus.map((item, index) => (
                  <div key={`upload-status-${item.file}-${index}`}>
                    <StatusIndicator type={item.status === 'success' ? 'success' : 'error'}>
                      {item.status === 'success'
                        ? intl.formatMessage(messages.uploadSucceeded, { type: uploadTypeLabel(item.type), file: item.file })
                        : intl.formatMessage(messages.uploadFailed, { type: uploadTypeLabel(item.type), file: item.file, error: item.error ? formatSaid(intl, item.error) : '' })}
                    </StatusIndicator>
                  </div>
                ))}
              </SpaceBetween>
            </Container>
          )}
        </SpaceBetween>
      </Container>

      <Table
        columnDefinitions={discoveryJobsColumns}
        items={paginatedJobs}
        loading={isLoadingJobs}
        loadingText={intl.formatMessage(messages.loadingJobs)}
        resizableColumns
        sortingColumn={sortingColumn}
        sortingDescending={sortingDescending}
        onSortingChange={({ detail }) => {
          setSortingColumn(detail.sortingColumn as { sortingField: string });
          setSortingDescending(detail.isDescending ?? false);
          setCurrentPage(1);
        }}
        selectionType="multi"
        selectedItems={selectedJobs}
        onSelectionChange={({ detail }) => setSelectedJobs(detail.selectedItems as DiscoveryJob[])}
        trackBy="jobId"
        visibleColumns={tablePreferences.visibleContent}
        variant="container"
        filter={
          <TextFilter
            filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
            filteringText={filterText}
            onChange={({ detail }) => {
              setFilterText(detail.filteringText);
              setCurrentPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={currentPage}
            pagesCount={totalPages}
            onChange={({ detail }) => setCurrentPage(detail.currentPageIndex)}
          />
        }
        empty={
          <Box textAlign="center" color="inherit">
            <b>
              <FormattedMessage {...messages.emptyTitle} />
            </b>
            <Box padding={{ bottom: 's' }} variant="p" color="inherit">
              {filterText ? intl.formatMessage(messages.emptyFiltered) : intl.formatMessage(messages.emptyNoJobs)}
            </Box>
          </Box>
        }
        header={
          <Header
            counter={`(${formatNumber(filteredJobs.length)})`}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Select
                  selectedOption={selectedTimeRange}
                  onChange={({ detail }) => {
                    setSelectedTimeRangeValue(detail.selectedOption.value ?? DEFAULT_TIME_RANGE);
                    setCurrentPage(1);
                  }}
                  options={TIME_RANGE_OPTIONS}
                  triggerVariant="option"
                />
                <Button
                  iconName="refresh"
                  variant="icon"
                  onClick={() => loadDiscoveryJobs()}
                  loading={isLoadingJobs}
                  ariaLabel={intl.formatMessage(messages.refreshJobs)}
                />
                <Button
                  iconName="remove"
                  variant="icon"
                  onClick={handleDeleteSelectedJobs}
                  loading={isDeleting}
                  disabled={selectedJobs.length === 0}
                  ariaLabel={intl.formatMessage(messages.deleteJobs)}
                />
              </SpaceBetween>
            }
          >
            <FormattedMessage {...messages.jobsHeader} />
          </Header>
        }
        preferences={
          <CollectionPreferences
            title={intl.formatMessage(messages.preferencesTitle)}
            confirmLabel={intl.formatMessage(messages.confirm)}
            cancelLabel={intl.formatMessage(messages.cancel)}
            preferences={tablePreferences}
            onConfirm={({ detail }) => setTablePreferences(detail as typeof tablePreferences)}
            pageSizePreference={{
              title: intl.formatMessage(messages.pageSizeTitle),
              options: [10, 25, 50].map((count) => ({ value: count, label: intl.formatMessage(messages.pageSizeOption, { count }) })),
            }}
            visibleContentPreference={{
              title: intl.formatMessage(messages.visibleColumnsTitle),
              options: [
                {
                  label: intl.formatMessage(messages.jobProperties),
                  options: [
                    { id: 'documentKey', label: intl.formatMessage(messages.columnDocument) },
                    { id: 'version', label: intl.formatMessage(messages.columnConfigProfile) },
                    { id: 'status', label: intl.formatMessage(messages.columnStatus) },
                    { id: 'createdAt', label: intl.formatMessage(messages.columnCreated) },
                    { id: 'elapsed', label: intl.formatMessage(messages.columnDuration) },
                    { id: 'result', label: intl.formatMessage(messages.columnResult) },
                    { id: 'jobId', label: intl.formatMessage(messages.columnJobId) },
                  ],
                },
              ],
            }}
          />
        }
      />

      <CreateConfigProfileModal
        visible={showCreateVersionModal}
        onDismiss={() => setShowCreateVersionModal(false)}
        defaultSourceVersion={selectedVersion?.value ?? null}
        infoText={intl.formatMessage(messages.createProfileInfo)}
        onCreated={async (versionName) => {
          setShowCreateVersionModal(false);
          await fetchVersions();
          setSelectedVersionName(versionName);
        }}
      />
    </SpaceBetween>
  );
};

export default DiscoveryPanel;
