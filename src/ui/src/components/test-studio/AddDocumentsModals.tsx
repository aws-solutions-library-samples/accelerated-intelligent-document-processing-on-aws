// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * AddDocumentsModals — the "Add documents" dialogs for an existing test set
 * (files matching a bucket pattern, a zip upload, or processed documents picked
 * from a list) plus the matching-files preview. Owns its own form state so the Test Sets table and a set's detail page
 * open the very same dialogs rather than two drifting copies.
 */

import React, { useEffect, useRef, useState } from 'react';
import type { SelectProps } from '@cloudscape-design/components';
import {
  Alert,
  Badge,
  Box,
  Button,
  DatePicker,
  ExpandableSection,
  FileUpload,
  FormField,
  Input,
  Modal,
  Select,
  SpaceBetween,
  TimeInput,
} from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';
import { addDocumentsToTestSet, addDocumentsToTestSetFromUpload, listBucketFiles } from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { bucketOptions, inUiLanguage, timeFilterOptions } from './testSetOptions';
import { customCutoffIsInvalid, modifiedAfterMessages, resolveModifiedAfter } from './modifiedAfter';
import AddProcessedDocumentsModal from './AddProcessedDocumentsModal';
import { createLatestResponseGuard } from './latestResponseOnly';
import { useFormatters } from '../../i18n/format';
import useFileTokenFormatters from '../common/useFileTokenFormatters';
import { defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  formatLeftOut,
  memberNames,
  patternPreviewMessages,
  setInputPattern,
  splitPatternMatches,
  type PatternPreview,
} from './patternPreview';
import { colorBackgroundCellShaded } from '@cloudscape-design/design-tokens';

const client = generateClient();

const MAX_ZIP_SIZE_BYTES = 1073741824; // 1 GB

/** Example patterns shown as the pattern field's placeholder: file patterns, not prose. */
const TESTSET_PATTERN_PLACEHOLDER = 'test-set-prefix*/input/*';
const INPUT_PATTERN_PLACEHOLDER = 'prefix*/*';
/** The time format the custom "Modified after" time is typed in; the same technical text as the format prop. */
const TIME_PLACEHOLDER = 'HH:mm:ss';

const messages = defineMessages<{
  patternHeader: { readonly name: string };
  uploadHeader: { readonly name: string };
  cancel: NoMessageValues;
  addDocuments: NoMessageValues;
  uploadAndAdd: NoMessageValues;
  sourceBucketLabel: NoMessageValues;
  sourceBucketDescription: NoMessageValues;
  filePatternLabel: NoMessageValues;
  filePatternDescriptionTestSet: NoMessageValues;
  filePatternDescriptionInput: NoMessageValues;
  checkFiles: NoMessageValues;
  modifiedAfterLabel: NoMessageValues;
  modifiedAfterDescription: NoMessageValues;
  datePlaceholder: NoMessageValues;
  chooseDate: NoMessageValues;
  chooseDateSelected: { readonly selectedDate: string };
  unlabeledNote: NoMessageValues;
  zipLabel: NoMessageValues;
  zipDescription: NoMessageValues;
  zipConstraint: NoMessageValues;
  zipChoose: NoMessageValues;
  zipDrop: NoMessageValues;
  zipRemove: { readonly index: number };
  zipErrorIcon: NoMessageValues;
  zipWarningIcon: NoMessageValues;
  structureHeader: NoMessageValues;
  structureOptionalNote: NoMessageValues;
  structureNote: { readonly b: MessageTag };
  matchingFilesHeader: { readonly count: number };
  close: NoMessageValues;
  noMatchingFiles: NoMessageValues;
  checkFailed: { readonly error: string };
  patternRequired: NoMessageValues;
  addNoData: NoMessageValues;
  addFailed: { readonly error: string };
  addingPattern: { readonly name: string };
  zipRequired: NoMessageValues;
  uploadUrlFailed: NoMessageValues;
  uploadFailed: { readonly status: string; readonly statusText: string };
  uploadingZip: { readonly name: string };
  zipTooLarge: { readonly size: string };
}>({
  patternHeader: {
    id: 'testStudio.addDocuments.patternHeader',
    defaultMessage: 'Add Documents to "{name}"',
    description: 'Header of the dialog that adds files matching a bucket pattern to a test set. {name} is the test set name.',
  },
  uploadHeader: {
    id: 'testStudio.addDocuments.uploadHeader',
    defaultMessage: 'Add Documents to "{name}" from Upload',
    description: 'Header of the dialog that adds the documents of an uploaded zip file to a test set. {name} is the test set name.',
  },
  cancel: {
    id: 'testStudio.addDocuments.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes an Add documents dialog without adding anything.',
  },
  addDocuments: {
    id: 'testStudio.addDocuments.addDocuments',
    defaultMessage: 'Add Documents',
    description: 'Button of the pattern dialog that adds the files a check found to the test set.',
  },
  uploadAndAdd: {
    id: 'testStudio.addDocuments.uploadAndAdd',
    defaultMessage: 'Upload and Add Documents',
    description: 'Button of the zip upload dialog that uploads the chosen zip file and adds its documents to the test set.',
  },
  sourceBucketLabel: {
    id: 'testStudio.addDocuments.sourceBucketLabel',
    defaultMessage: 'Source Bucket',
    description: 'Label of the field that chooses which bucket (Input Bucket or Test Set Bucket) to search for files to add.',
  },
  sourceBucketDescription: {
    id: 'testStudio.addDocuments.sourceBucketDescription',
    defaultMessage: 'Select the bucket to search for files',
    description: 'Help text under the Source Bucket field.',
  },
  filePatternLabel: {
    id: 'testStudio.addDocuments.filePatternLabel',
    defaultMessage: 'File Pattern',
    description: 'Label of the field where a file pattern with wildcards is typed to find files to add.',
  },
  filePatternDescriptionTestSet: {
    id: 'testStudio.addDocuments.filePatternDescriptionTestSet',
    defaultMessage:
      'Use * for one folder level and ** for any depth; the folder path before the first wildcard is exact, the rest ignores case. Examples: test-set-name/input/*, test-set-name/input/**, test-set-prefix*/input/file-prefix*',
    description:
      'Help text under the File Pattern field when the Test Set Bucket is the source. * and ** are wildcards; keep them and the example patterns as they are.',
  },
  filePatternDescriptionInput: {
    id: 'testStudio.addDocuments.filePatternDescriptionInput',
    defaultMessage:
      'Use * for one folder level and ** for any depth; the folder path before the first wildcard is exact, the rest ignores case. Examples: prefix*, folder-name/*, folder-name/**/*.pdf, folder-prefix*/file-prefix*',
    description:
      'Help text under the File Pattern field when the Input Bucket is the source. * and ** are wildcards; keep them and the example patterns as they are.',
  },
  checkFiles: {
    id: 'testStudio.addDocuments.checkFiles',
    defaultMessage: 'Check Files',
    description: 'Button beside the File Pattern field that lists how many files the pattern matches before anything is added.',
  },
  modifiedAfterLabel: {
    id: 'testStudio.addDocuments.modifiedAfterLabel',
    defaultMessage: 'Modified after',
    description: 'Label of the filter that keeps only files changed within a recent time period.',
  },
  modifiedAfterDescription: {
    id: 'testStudio.addDocuments.modifiedAfterDescription',
    defaultMessage: 'Optional: only include files modified within this time period',
    description: 'Help text under the Modified after filter.',
  },
  datePlaceholder: {
    id: 'testStudio.addDocuments.datePlaceholder',
    defaultMessage: 'YYYY/MM/DD',
    description:
      'Placeholder of the custom date field of the Modified after filter, showing the order of year, month and day to type. Keep the parts in the order the field reads.',
  },
  chooseDate: {
    id: 'testStudio.addDocuments.chooseDate',
    defaultMessage: 'Choose date',
    description: 'Screen reader label of the button that opens the calendar of the custom date field, when no date is chosen.',
  },
  chooseDateSelected: {
    id: 'testStudio.addDocuments.chooseDateSelected',
    defaultMessage: 'Choose date, selected date is {selectedDate}',
    description:
      'Screen reader label of the button that opens the calendar of the custom date field, when a date is chosen. {selectedDate} is that date as the field shows it.',
  },
  unlabeledNote: {
    id: 'testStudio.addDocuments.unlabeledNote',
    defaultMessage:
      'Files without matching baseline data in the evaluation bucket are added unlabeled. If this set is labeled, one of them makes it read as unlabeled until it is draft-labeled; its existing labels are kept.',
    description:
      'Notice in the pattern dialog for the Input Bucket: files that have no ground truth in the evaluation bucket are still added, as unlabeled documents.',
  },
  zipLabel: {
    id: 'testStudio.addDocuments.zipLabel',
    defaultMessage: 'Zip File',
    description: 'Label of the field that chooses the zip file to upload in the zip upload dialog.',
  },
  zipDescription: {
    id: 'testStudio.addDocuments.zipDescription',
    defaultMessage: 'Select a zip file containing documents and baseline data to add',
    description: 'Help text under the Zip File field.',
  },
  zipConstraint: {
    id: 'testStudio.addDocuments.zipConstraint',
    defaultMessage: 'Single .zip file',
    description: 'Constraint text under the zip file picker: exactly one file with the .zip extension.',
  },
  zipChoose: {
    id: 'testStudio.addDocuments.zipChoose',
    defaultMessage: 'Choose zip file',
    description: 'Button of the zip file picker that opens the file chooser.',
  },
  zipDrop: {
    id: 'testStudio.addDocuments.zipDrop',
    defaultMessage: 'Drop a zip file to upload',
    description: 'Text of the zip file picker while a file is dragged over it.',
  },
  zipRemove: {
    id: 'testStudio.addDocuments.zipRemove',
    defaultMessage: 'Remove file {index}',
    description: 'Screen reader label of the button that removes the chosen zip file. {index} is the file position, starting at 1.',
  },
  zipErrorIcon: {
    id: 'testStudio.addDocuments.zipErrorIcon',
    defaultMessage: 'Error',
    description: 'Screen reader label of the error icon beside a zip file the picker refuses.',
  },
  zipWarningIcon: {
    id: 'testStudio.addDocuments.zipWarningIcon',
    defaultMessage: 'Warning',
    description: 'Screen reader label of the warning icon beside a zip file the picker flags.',
  },
  structureHeader: {
    id: 'testStudio.addDocuments.structureHeader',
    defaultMessage: 'View required file structure',
    description: 'Header of the expandable section that draws the folder layout a zip file must have.',
  },
  structureOptionalNote: {
    id: 'testStudio.addDocuments.structureOptionalNote',
    defaultMessage: '(optional — omit to add unlabeled documents)',
    description:
      'Note written on its own line under the baseline/ folder in the drawing of the required zip layout: the folder can be left out. Keep it short; it is one line of a text drawing.',
  },
  structureNote: {
    id: 'testStudio.addDocuments.structureNote',
    defaultMessage:
      'Include a <b>baseline/</b> folder to bring labels with the documents; a zip with only <b>input/</b> adds unlabeled documents, which you can draft-label afterwards. When <b>baseline/</b> is present, every document must have a folder of the same name.',
    description:
      'Notice under the required zip layout. <b>…</b> marks a folder name (baseline/ or input/) shown in bold; keep the folder names as they are.',
  },
  matchingFilesHeader: {
    id: 'testStudio.addDocuments.matchingFilesHeader',
    defaultMessage: 'Matching Files ({count, number})',
    description: 'Header of the dialog listing the files a pattern matched. {count} is how many files matched.',
  },
  close: {
    id: 'testStudio.addDocuments.close',
    defaultMessage: 'Close',
    description: 'Button that closes the Matching Files list.',
  },
  noMatchingFiles: {
    id: 'testStudio.addDocuments.noMatchingFiles',
    defaultMessage: 'No matching files found',
    description: 'Shown in the Matching Files list when the pattern matched nothing.',
  },
  checkFailed: {
    id: 'testStudio.addDocuments.checkFailed',
    defaultMessage: 'Failed to check files: {error}',
    description: 'Error shown when Check Files fails. {error} is the error message from the server.',
  },
  patternRequired: {
    id: 'testStudio.addDocuments.patternRequired',
    defaultMessage: 'File pattern is required',
    description: 'Error shown when the pattern dialog is submitted with an empty File Pattern field.',
  },
  addNoData: {
    id: 'testStudio.addDocuments.addNoData',
    defaultMessage: 'Failed to add documents - no data returned',
    description: 'Error shown when the server accepted the add but returned nothing.',
  },
  addFailed: {
    id: 'testStudio.addDocuments.addFailed',
    defaultMessage: 'Failed to add documents: {error}',
    description: 'Error shown when adding documents to the test set fails. {error} is the error message.',
  },
  addingPattern: {
    id: 'testStudio.addDocuments.addingPattern',
    defaultMessage: 'Adding documents to test set "{name}"...',
    description: 'Message shown on the page after files were submitted to a test set by pattern. {name} is the test set name.',
  },
  zipRequired: {
    id: 'testStudio.addDocuments.zipRequired',
    defaultMessage: 'Zip file is required',
    description: 'Error shown when the zip upload dialog is submitted with no zip file chosen.',
  },
  uploadUrlFailed: {
    id: 'testStudio.addDocuments.uploadUrlFailed',
    defaultMessage: 'Failed to get upload URL from server',
    description: 'Error shown when the server gave no address to upload the zip file to.',
  },
  uploadFailed: {
    id: 'testStudio.addDocuments.uploadFailed',
    defaultMessage: 'Upload failed: {status} {statusText}',
    description:
      'Error shown when the zip file upload is refused. {status} is the HTTP status code and {statusText} its short English reason text.',
  },
  uploadingZip: {
    id: 'testStudio.addDocuments.uploadingZip',
    defaultMessage: 'Uploading documents to test set "{name}". Zip file is being processed.',
    description: 'Message shown on the page after a zip file was uploaded to a test set. {name} is the test set name.',
  },
  zipTooLarge: {
    id: 'testStudio.addDocuments.zipTooLarge',
    defaultMessage: 'Zip file size ({size} GB) exceeds maximum limit of 1 GB',
    description: 'Error shown when the chosen zip file is over the 1 GB limit. {size} is the chosen file size in GB, already formatted.',
  },
});

/** Where the translated optional note goes in the drawing below. */
const OPTIONAL_NOTE_MARKER = '<optional-note>';

/**
 * The drawing of the zip layout: file and folder names, which stay as they are. The marker is the only prose slot.
 * Users see it, so it has no ALL-CAPS name, which the string-debt gate would skip: the gate counts it (ruling 40e).
 */
const requiredStructure = `documents.zip
└── documents/
    ├── input/
    │   ├── document1.pdf
    │   └── document2.pdf
    └── baseline/
        ${OPTIONAL_NOTE_MARKER}
        ├── document1.pdf/
        │   └── sections/
        │       └── 1/
        │           └── result.json
        └── document2.pdf/
            └── sections/
                └── 1/
                    └── result.json`;

const buildRequiredStructure = (optionalNote: string): string => requiredStructure.replace(OPTIONAL_NOTE_MARKER, () => optionalNote);

export type AddDocumentsMode = 'pattern' | 'upload' | 'documents';

export interface AddDocumentsTarget {
  id: string;
  name: string;
  /** Prefills the pattern dialog, so the pattern that built the set can be reused. */
  filePattern?: string | null;
}

/** What the caller learns when a dialog submits; enough to update its own view of the set. */
export interface AddDocumentsResult {
  kind: AddDocumentsMode;
  message: string;
  testSet: {
    id: string;
    name?: string;
    fileCount?: number | null;
    status?: string | null;
    lastAddResult?: string | null;
  };
}

interface AddDocumentsModalsProps {
  testSet: AddDocumentsTarget | null;
  /** Which dialog is open; null closes both. */
  mode: AddDocumentsMode | null;
  onDismiss: () => void;
  onSubmitted: (result: AddDocumentsResult) => void;
}

const AddDocumentsModals = ({ testSet, mode, onDismiss, onSubmitted }: AddDocumentsModalsProps): React.JSX.Element => {
  const { formatFixed } = useFormatters();
  const intl = useIntl();
  const fileTokenFormatters = useFileTokenFormatters();
  const bucketChoices = bucketOptions(intl);
  const timeFilterChoices = timeFilterOptions(intl);
  const [filePattern, setFilePattern] = useState('');
  const [selectedBucket, setSelectedBucket] = useState<SelectProps.Option>(bucketChoices[0]);
  const [selectedTimeFilter, setSelectedTimeFilter] = useState<SelectProps.Option>(timeFilterChoices[0]);
  const [customDate, setCustomDate] = useState('');
  const [customTime, setCustomTime] = useState('00:00:00');
  const [matchingFiles, setMatchingFiles] = useState<string[]>([]);
  const [preview, setPreview] = useState<PatternPreview | null>(null);
  // The cutoff the preview above was computed against. A relative window ("last
  // 24 hours") is resolved to an absolute time when Check Files is sent, and Add
  // sends that same time: resolving it again would move the cutoff later and
  // leave out counted files that aged out in between. Cleared with the preview.
  const [checkedCutoff, setCheckedCutoff] = useState<{ modifiedAfter: string | undefined } | null>(null);
  const [showFilesModal, setShowFilesModal] = useState(false);
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [showFileStructure, setShowFileStructure] = useState(() => localStorage.getItem('testset-show-file-structure') !== 'false');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  // Check Files' reply is about the inputs it was sent with; one landing after an
  // edit (or after the dialog reopened) describes a source the form no longer shows.
  const checkGuard = useRef(createLatestResponseGuard());

  // Fresh form each time a dialog opens, seeded from the target set.
  useEffect(() => {
    // Closing invalidates a check still running, as opening does, so its reply
    // cannot open the Matching Files list over the page once the dialog is gone.
    checkGuard.current.claim();
    if (!mode) return;
    setFilePattern(mode === 'pattern' ? (testSet?.filePattern ?? '') : '');
    setSelectedBucket(bucketChoices[0]);
    setSelectedTimeFilter(timeFilterChoices[0]);
    setCustomDate('');
    setCustomTime('00:00:00');
    setMatchingFiles([]);
    setPreview(null);
    setCheckedCutoff(null);
    setZipFile(null);
    setError('');
  }, [mode, testSet?.id]);

  /** What the last Check Files found the copy would add; nothing until a check runs. */
  const fileCount = preview?.documents.length ?? 0;
  const leftOut = preview ? formatLeftOut(intl, preview) : '';

  /** A changed source, pattern or time filter makes the last check's result stale. */
  const clearCheck = () => {
    checkGuard.current.claim();
    setPreview(null);
    setCheckedCutoff(null);
  };

  const close = () => {
    setError('');
    onDismiss();
  };

  // "Modified after" is shown for the Input bucket only, so a filter left set
  // before switching to the Test Set bucket neither applies nor blocks a check.
  const timeFilterValue = selectedBucket.value === 'input' ? selectedTimeFilter.value : undefined;
  const customDateTimeInvalid = customCutoffIsInvalid(timeFilterValue, customDate, customTime);
  const getModifiedAfterTimestamp = (): string | undefined => resolveModifiedAfter(timeFilterValue, customDate, customTime);

  const handleCheckFiles = async () => {
    if (!filePattern.trim() || !testSet) return;
    if (customDateTimeInvalid) {
      setError(intl.formatMessage(modifiedAfterMessages.invalidCustomDateTime));
      return;
    }
    setError('');
    const bucketType = selectedBucket.value ?? '';
    const isCurrent = checkGuard.current.claim();
    const modifiedAfter = getModifiedAfterTimestamp();
    setLoading(true);
    try {
      // The set's own input/ folder is listed alongside the pattern, because the
      // copy leaves a file the set already holds as it is and the count should say so.
      const [result, existing] = await Promise.all([
        client.graphql({
          query: listBucketFiles,
          variables: { bucketType, filePattern: filePattern.trim(), modifiedAfter },
        }),
        client.graphql({
          query: listBucketFiles,
          variables: { bucketType: 'testset', filePattern: setInputPattern(testSet.id) },
        }),
      ]);
      const files = (result.data.listBucketFiles || []).filter((f): f is string => f !== null);
      const members = memberNames(
        testSet.id,
        (existing.data.listBucketFiles || []).filter((f): f is string => f !== null),
      );
      if (!isCurrent()) return;
      const split = splitPatternMatches(bucketType, files, members);
      setMatchingFiles(files);
      setPreview(split);
      setCheckedCutoff({ modifiedAfter });
      setShowFilesModal(true);
    } catch (err) {
      if (isCurrent()) setError(intl.formatMessage(messages.checkFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
    }
  };

  const handleAddByPattern = async () => {
    if (!testSet) return;
    if (!filePattern.trim()) {
      setError(intl.formatMessage(messages.patternRequired));
      return;
    }
    setLoading(true);
    try {
      const result = await client.graphql({
        query: addDocumentsToTestSet,
        variables: {
          testSetId: testSet.id,
          filePattern: filePattern.trim(),
          bucketType: selectedBucket.value ?? '',
          fileCount,
          // Add is enabled only once a check has answered, so the stored cutoff is
          // there; resolving now covers a future path that enables Add without one.
          modifiedAfter: checkedCutoff ? checkedCutoff.modifiedAfter : getModifiedAfterTimestamp(),
        },
      });
      const updated = result.data.addDocumentsToTestSet;
      if (!updated) {
        setError(intl.formatMessage(messages.addNoData));
        return;
      }
      setError('');
      onSubmitted({
        kind: 'pattern',
        message: intl.formatMessage(messages.addingPattern, { name: testSet.name }),
        testSet: updated,
      });
    } catch (err) {
      setError(intl.formatMessage(messages.addFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
    }
  };

  const handleAddByUpload = async () => {
    if (!testSet) return;
    if (!zipFile) {
      setError(intl.formatMessage(messages.zipRequired));
      return;
    }
    setLoading(true);
    try {
      const result = await client.graphql({
        query: addDocumentsToTestSetFromUpload,
        variables: { input: { testSetId: testSet.id, fileName: zipFile.name, fileSize: zipFile.size } },
      });
      const response = result.data.addDocumentsToTestSetFromUpload;
      if (!response || !response.presignedUrl) {
        throw new Error(intl.formatMessage(messages.uploadUrlFailed));
      }
      const presigned = JSON.parse(response.presignedUrl);
      const formData = new FormData();
      Object.entries(presigned.fields as Record<string, string>).forEach(([key, value]) => formData.append(key, value));
      formData.append('file', zipFile);
      const uploadResponse = await fetch(presigned.url, { method: 'POST', body: formData });
      if (!uploadResponse.ok) {
        throw new Error(
          intl.formatMessage(messages.uploadFailed, { status: String(uploadResponse.status), statusText: uploadResponse.statusText }),
        );
      }
      setError('');
      onSubmitted({
        kind: 'upload',
        message: intl.formatMessage(messages.uploadingZip, { name: testSet.name }),
        // The extractor flips the set back to COMPLETED when it has recounted.
        testSet: { id: testSet.id, status: 'UPDATING' },
      });
    } catch (err) {
      setError(intl.formatMessage(messages.addFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
    }
  };

  const targetName = testSet?.name ?? '';

  return (
    <>
      <Modal
        visible={mode === 'pattern'}
        onDismiss={close}
        header={intl.formatMessage(messages.patternHeader, { name: targetName })}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={close}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" loading={loading} onClick={handleAddByPattern} disabled={fileCount === 0}>
                {intl.formatMessage(messages.addDocuments)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {mode === 'pattern' && error && <Alert type="error">{error}</Alert>}

          <FormField
            label={intl.formatMessage(messages.sourceBucketLabel)}
            description={intl.formatMessage(messages.sourceBucketDescription)}
          >
            <Select
              selectedOption={inUiLanguage(bucketChoices, selectedBucket)}
              onChange={({ detail }) => {
                setSelectedBucket(detail.selectedOption);
                clearCheck();
              }}
              options={bucketChoices}
            />
          </FormField>

          <FormField
            label={intl.formatMessage(messages.filePatternLabel)}
            description={
              selectedBucket.value === 'testset'
                ? intl.formatMessage(messages.filePatternDescriptionTestSet)
                : intl.formatMessage(messages.filePatternDescriptionInput)
            }
          >
            <SpaceBetween direction="horizontal" size="xs">
              <Input
                value={filePattern}
                onChange={({ detail }) => {
                  setFilePattern(detail.value);
                  clearCheck();
                }}
                placeholder={selectedBucket.value === 'testset' ? TESTSET_PATTERN_PLACEHOLDER : INPUT_PATTERN_PLACEHOLDER}
              />
              <Button disabled={!filePattern.trim()} loading={loading} onClick={handleCheckFiles}>
                {intl.formatMessage(messages.checkFiles)}
              </Button>
            </SpaceBetween>
          </FormField>

          {selectedBucket.value === 'input' && (
            <FormField
              label={intl.formatMessage(messages.modifiedAfterLabel)}
              description={intl.formatMessage(messages.modifiedAfterDescription)}
              errorText={customDateTimeInvalid ? intl.formatMessage(modifiedAfterMessages.invalidCustomDateTime) : undefined}
            >
              <SpaceBetween size="xs">
                <Select
                  selectedOption={inUiLanguage(timeFilterChoices, selectedTimeFilter)}
                  onChange={({ detail }) => {
                    setSelectedTimeFilter(detail.selectedOption);
                    clearCheck();
                  }}
                  options={timeFilterChoices}
                />
                {selectedTimeFilter.value === 'custom' && (
                  <SpaceBetween size="xs" direction="horizontal">
                    <DatePicker
                      value={customDate}
                      onChange={({ detail }) => {
                        setCustomDate(detail.value);
                        clearCheck();
                      }}
                      placeholder={intl.formatMessage(messages.datePlaceholder)}
                      openCalendarAriaLabel={(selectedDate) =>
                        selectedDate
                          ? intl.formatMessage(messages.chooseDateSelected, { selectedDate })
                          : intl.formatMessage(messages.chooseDate)
                      }
                    />
                    <TimeInput
                      value={customTime}
                      onChange={({ detail }) => {
                        setCustomTime(detail.value);
                        clearCheck();
                      }}
                      format="hh:mm:ss"
                      placeholder={TIME_PLACEHOLDER}
                    />
                    <Box variant="small" padding={{ top: 'xs' }}>
                      {intl.formatMessage(modifiedAfterMessages.customTimeIsUtc)}
                    </Box>
                  </SpaceBetween>
                )}
              </SpaceBetween>
            </FormField>
          )}

          {fileCount > 0 && (
            <Box>
              <Badge color="green">{intl.formatMessage(patternPreviewMessages.filesToAdd, { count: fileCount })}</Badge>
              {leftOut && (
                <Box variant="small" display="inline" padding={{ left: 'xs' }}>
                  {intl.formatMessage(patternPreviewMessages.leftOutNote, { leftOut })}
                </Box>
              )}
            </Box>
          )}

          {fileCount === 0 && preview && matchingFiles.length > 0 && (
            <Alert type="warning">{intl.formatMessage(patternPreviewMessages.noneToAdd, { count: matchingFiles.length, leftOut })}</Alert>
          )}

          {selectedBucket.value === 'input' && <Alert type="info">{intl.formatMessage(messages.unlabeledNote)}</Alert>}
        </SpaceBetween>
      </Modal>

      <Modal
        visible={mode === 'upload'}
        onDismiss={close}
        header={intl.formatMessage(messages.uploadHeader, { name: targetName })}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={close}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button variant="primary" loading={loading} onClick={handleAddByUpload} disabled={!zipFile}>
                {intl.formatMessage(messages.uploadAndAdd)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {mode === 'upload' && error && <Alert type="error">{error}</Alert>}

          <FormField label={intl.formatMessage(messages.zipLabel)} description={intl.formatMessage(messages.zipDescription)}>
            <ExpandableSection
              headerText={intl.formatMessage(messages.structureHeader)}
              variant="footer"
              expanded={showFileStructure}
              onChange={({ detail }) => {
                setShowFileStructure(detail.expanded);
                localStorage.setItem('testset-show-file-structure', detail.expanded.toString());
              }}
            >
              <Box margin={{ bottom: 's' }}>
                <pre
                  style={{
                    backgroundColor: colorBackgroundCellShaded,
                    padding: '12px',
                    borderRadius: '4px',
                    fontSize: '12px',
                    overflow: 'auto',
                  }}
                >
                  {buildRequiredStructure(intl.formatMessage(messages.structureOptionalNote))}
                </pre>
              </Box>
              <Alert type="info">{intl.formatMessage(messages.structureNote, { b: (chunks) => <b>{chunks}</b> })}</Alert>
            </ExpandableSection>
            <FileUpload
              value={zipFile ? [zipFile] : []}
              accept=".zip"
              showFileSize
              constraintText={intl.formatMessage(messages.zipConstraint)}
              i18nStrings={{
                // The chosen zip's size and date in the UI's language; Cloudscape's defaults are English only.
                ...fileTokenFormatters,
                uploadButtonText: () => intl.formatMessage(messages.zipChoose),
                dropzoneText: () => intl.formatMessage(messages.zipDrop),
                removeFileAriaLabel: (fileIndex: number) => intl.formatMessage(messages.zipRemove, { index: fileIndex + 1 }),
                errorIconAriaLabel: intl.formatMessage(messages.zipErrorIcon),
                warningIconAriaLabel: intl.formatMessage(messages.zipWarningIcon),
              }}
              onChange={({ detail }) => {
                const file = detail.value[0];
                if (!file) {
                  setZipFile(null);
                  return;
                }
                if (file.size > MAX_ZIP_SIZE_BYTES) {
                  setError(intl.formatMessage(messages.zipTooLarge, { size: formatFixed(file.size / 1024 / 1024 / 1024, 2) }));
                  setZipFile(null);
                  return;
                }
                setZipFile(file);
                setError('');
              }}
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      {mode === 'documents' ? <AddProcessedDocumentsModal visible testSet={testSet} onDismiss={close} onSubmitted={onSubmitted} /> : null}

      <Modal
        visible={showFilesModal}
        onDismiss={() => setShowFilesModal(false)}
        header={intl.formatMessage(messages.matchingFilesHeader, { count: matchingFiles.length })}
        footer={
          <Box float="right">
            <Button onClick={() => setShowFilesModal(false)}>{intl.formatMessage(messages.close)}</Button>
          </Box>
        }
      >
        <Box>
          {matchingFiles.length > 0 ? (
            <ul style={{ fontSize: '12px' }}>
              {matchingFiles.map((file) => (
                <li key={file}>{file}</li>
              ))}
            </ul>
          ) : (
            <Box textAlign="center">{intl.formatMessage(messages.noMatchingFiles)}</Box>
          )}
        </Box>
      </Modal>
    </>
  );
};

export default AddDocumentsModals;
