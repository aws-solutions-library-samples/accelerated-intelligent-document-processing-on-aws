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
import { BUCKET_OPTIONS, TIME_FILTER_OPTIONS } from './testSetOptions';
import { customCutoffIsInvalid, modifiedAfterMessages, resolveModifiedAfter } from './modifiedAfter';
import AddProcessedDocumentsModal from './AddProcessedDocumentsModal';
import { createLatestResponseGuard } from './latestResponseOnly';
import { useFormatters } from '../../i18n/format';
import { useIntl } from 'react-intl';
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

const REQUIRED_STRUCTURE = `documents.zip
└── documents/
    ├── input/
    │   ├── document1.pdf
    │   └── document2.pdf
    └── baseline/                 (optional — omit to add unlabeled documents)
        ├── document1.pdf/
        │   └── sections/
        │       └── 1/
        │           └── result.json
        └── document2.pdf/
            └── sections/
                └── 1/
                    └── result.json`;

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
  const [filePattern, setFilePattern] = useState('');
  const [selectedBucket, setSelectedBucket] = useState<SelectProps.Option>(BUCKET_OPTIONS[0]);
  const [selectedTimeFilter, setSelectedTimeFilter] = useState<SelectProps.Option>(TIME_FILTER_OPTIONS[0]);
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
  const fileInputRef = useRef<HTMLInputElement | null>(null);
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
    setSelectedBucket(BUCKET_OPTIONS[0]);
    setSelectedTimeFilter(TIME_FILTER_OPTIONS[0]);
    setCustomDate('');
    setCustomTime('00:00:00');
    setMatchingFiles([]);
    setPreview(null);
    setCheckedCutoff(null);
    setZipFile(null);
    if (fileInputRef.current) fileInputRef.current.value = '';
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
      if (isCurrent()) setError(`Failed to check files: ${getErrorMessage(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const handleAddByPattern = async () => {
    if (!testSet) return;
    if (!filePattern.trim()) {
      setError('File pattern is required');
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
        setError('Failed to add documents - no data returned');
        return;
      }
      setError('');
      onSubmitted({
        kind: 'pattern',
        message: `Adding documents to test set "${testSet.name}"...`,
        testSet: updated,
      });
    } catch (err) {
      setError(`Failed to add documents: ${getErrorMessage(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const handleAddByUpload = async () => {
    if (!testSet) return;
    if (!zipFile) {
      setError('Zip file is required');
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
        throw new Error('Failed to get upload URL from server');
      }
      const presigned = JSON.parse(response.presignedUrl);
      const formData = new FormData();
      Object.entries(presigned.fields as Record<string, string>).forEach(([key, value]) => formData.append(key, value));
      formData.append('file', zipFile);
      const uploadResponse = await fetch(presigned.url, { method: 'POST', body: formData });
      if (!uploadResponse.ok) {
        throw new Error(`Upload failed: ${uploadResponse.status} ${uploadResponse.statusText}`);
      }
      setError('');
      onSubmitted({
        kind: 'upload',
        message: `Uploading documents to test set "${testSet.name}". Zip file is being processed.`,
        // The extractor flips the set back to COMPLETED when it has recounted.
        testSet: { id: testSet.id, status: 'UPDATING' },
      });
    } catch (err) {
      setError(`Failed to add documents: ${getErrorMessage(err)}`);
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
        header={`Add Documents to "${targetName}"`}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={close}>
                Cancel
              </Button>
              <Button variant="primary" loading={loading} onClick={handleAddByPattern} disabled={fileCount === 0}>
                Add Documents
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {mode === 'pattern' && error && <Alert type="error">{error}</Alert>}

          <FormField label="Source Bucket" description="Select the bucket to search for files">
            <Select
              selectedOption={selectedBucket}
              onChange={({ detail }) => {
                setSelectedBucket(detail.selectedOption);
                clearCheck();
              }}
              options={BUCKET_OPTIONS}
            />
          </FormField>

          <FormField
            label="File Pattern"
            description={
              selectedBucket.value === 'testset'
                ? 'Use * for one folder level and ** for any depth; the folder path before the first wildcard is exact, the rest ignores case. Examples: test-set-name/input/*, test-set-name/input/**, test-set-prefix*/input/file-prefix*'
                : 'Use * for one folder level and ** for any depth; the folder path before the first wildcard is exact, the rest ignores case. Examples: prefix*, folder-name/*, folder-name/**/*.pdf, folder-prefix*/file-prefix*'
            }
          >
            <SpaceBetween direction="horizontal" size="xs">
              <Input
                value={filePattern}
                onChange={({ detail }) => {
                  setFilePattern(detail.value);
                  clearCheck();
                }}
                placeholder={selectedBucket.value === 'testset' ? 'test-set-prefix*/input/*' : 'prefix*/*'}
              />
              <Button disabled={!filePattern.trim()} loading={loading} onClick={handleCheckFiles}>
                Check Files
              </Button>
            </SpaceBetween>
          </FormField>

          {selectedBucket.value === 'input' && (
            <FormField
              label="Modified after"
              description="Optional: only include files modified within this time period"
              errorText={customDateTimeInvalid ? intl.formatMessage(modifiedAfterMessages.invalidCustomDateTime) : undefined}
            >
              <SpaceBetween size="xs">
                <Select
                  selectedOption={selectedTimeFilter}
                  onChange={({ detail }) => {
                    setSelectedTimeFilter(detail.selectedOption);
                    clearCheck();
                  }}
                  options={TIME_FILTER_OPTIONS}
                />
                {selectedTimeFilter.value === 'custom' && (
                  <SpaceBetween size="xs" direction="horizontal">
                    <DatePicker
                      value={customDate}
                      onChange={({ detail }) => {
                        setCustomDate(detail.value);
                        clearCheck();
                      }}
                      placeholder="YYYY/MM/DD"
                      openCalendarAriaLabel={(selectedDate) => `Choose date${selectedDate ? `, selected date is ${selectedDate}` : ''}`}
                    />
                    <TimeInput
                      value={customTime}
                      onChange={({ detail }) => {
                        setCustomTime(detail.value);
                        clearCheck();
                      }}
                      format="hh:mm:ss"
                      placeholder="HH:mm:ss"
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

          {selectedBucket.value === 'input' && (
            <Alert type="info">
              Files without matching baseline data in the evaluation bucket are added unlabeled. If this set is labeled, one of them makes
              it read as unlabeled until it is draft-labeled; its existing labels are kept.
            </Alert>
          )}
        </SpaceBetween>
      </Modal>

      <Modal
        visible={mode === 'upload'}
        onDismiss={close}
        header={`Add Documents to "${targetName}" from Upload`}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={close}>
                Cancel
              </Button>
              <Button variant="primary" loading={loading} onClick={handleAddByUpload} disabled={!zipFile}>
                Upload and Add Documents
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {mode === 'upload' && error && <Alert type="error">{error}</Alert>}

          <FormField label="Zip File" description="Select a zip file containing documents and baseline data to add">
            <ExpandableSection
              headerText="View required file structure"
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
                  {REQUIRED_STRUCTURE}
                </pre>
              </Box>
              <Alert type="info">
                Include a <b>baseline/</b> folder to bring labels with the documents; a zip with only <b>input/</b> adds unlabeled
                documents, which you can draft-label afterwards. When <b>baseline/</b> is present, every document must have a folder of the
                same name.
              </Alert>
            </ExpandableSection>
            <input
              ref={fileInputRef}
              type="file"
              accept=".zip"
              aria-label="Zip file"
              onChange={(e) => {
                const file = e.target.files?.[0];
                if (!file) {
                  setZipFile(null);
                  return;
                }
                if (file.size > MAX_ZIP_SIZE_BYTES) {
                  setError(`Zip file size (${formatFixed(file.size / 1024 / 1024 / 1024, 2)} GB) exceeds maximum limit of 1 GB`);
                  setZipFile(null);
                  return;
                }
                setZipFile(file);
                setError('');
              }}
              style={{ width: '100%', padding: '8px' }}
            />
            {zipFile && (
              <Box margin={{ top: 'xs' }}>
                <Badge color="blue">
                  {zipFile.name} ({formatFixed(zipFile.size / 1024 / 1024, 1)} MB)
                </Badge>
              </Box>
            )}
          </FormField>
        </SpaceBetween>
      </Modal>

      {mode === 'documents' ? <AddProcessedDocumentsModal visible testSet={testSet} onDismiss={close} onSubmitted={onSubmitted} /> : null}

      <Modal
        visible={showFilesModal}
        onDismiss={() => setShowFilesModal(false)}
        header={`Matching Files (${matchingFiles.length})`}
        footer={
          <Box float="right">
            <Button onClick={() => setShowFilesModal(false)}>Close</Button>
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
            <Box textAlign="center">No matching files found</Box>
          )}
        </Box>
      </Modal>
    </>
  );
};

export default AddDocumentsModals;
