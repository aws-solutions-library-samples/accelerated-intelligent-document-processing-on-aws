// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useEffect, useState } from 'react';
import type { SelectProps, IconProps } from '@cloudscape-design/components';
import { Container, Header, SpaceBetween, Button, FormField, Select, Alert, Textarea, Input } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { startTestRun, getTestSets, getTestSetVersions } from '../../graphql/generated';
import handlePrint from './PrintUtils';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import ConfigRevisionSelector from '../common/ConfigRevisionSelector';
import useUserRole from '../../hooks/use-user-role';
import { mayWriteProfile } from '../discovery/writableProfiles';
import { getErrorMessage } from '../../utils/errorUtils';
import { testSetVersionOptions, CURRENT_LABELS, NO_STORED_LABELS, type TestSetVersionOption } from './testSetVersionOptions';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type GqlResult = { data: Record<string, any> };

const client = generateClient();
const logger = new ConsoleLogger('TestRunner');

const messages = defineMessages<{
  title: NoMessageValues;
  description: NoMessageValues;
  runTest: NoMessageValues;
  print: NoMessageValues;
  loadFailed: { readonly error: string };
  selectTestSetError: NoMessageValues;
  filesNotPositive: NoMessageValues;
  filesTooMany: { readonly max: number };
  selectTestSetReason: NoMessageValues;
  noDocuments: NoMessageValues;
  testSetOption: { readonly name: string; readonly count: number };
  testSetOptionWithPattern: { readonly name: string; readonly pattern: string; readonly count: number };
  pattern: { readonly pattern: string };
  uploadedTestSet: NoMessageValues;
  testSetLabel: NoMessageValues;
  testSetDescription: NoMessageValues;
  testSetPlaceholder: NoMessageValues;
  testSetsLoading: NoMessageValues;
  testSetsEmpty: NoMessageValues;
  versionLabel: NoMessageValues;
  versionDescription: NoMessageValues;
  currentLabels: NoMessageValues;
  currentLabelsDescription: NoMessageValues;
  noStoredLabels: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  profilesLoading: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  revisionDescription: NoMessageValues;
  filesLabel: NoMessageValues;
  filesHintNoSet: NoMessageValues;
  filesHintMax: { readonly max: number };
  filesHint: NoMessageValues;
  filesPlaceholderNoSet: NoMessageValues;
  filesPlaceholder: { readonly max: number };
  contextLabel: NoMessageValues;
  contextDescription: NoMessageValues;
  contextTooLong: NoMessageValues;
  contextPlaceholder: NoMessageValues;
}>({
  title: {
    id: 'testStudio.runner.title',
    defaultMessage: 'Run Test Set',
    description: 'Heading of the form on the Test Executions tab of Test Studio that starts a test run.',
  },
  description: {
    id: 'testStudio.runner.description',
    defaultMessage: 'Select a test set and execute test runs for document processing',
    description: 'Description under the Run Test Set heading of the Test Executions tab.',
  },
  runTest: {
    id: 'testStudio.runner.runTest',
    defaultMessage: 'Run Test',
    description: 'Primary button of the Run Test Set form that starts a test run of the chosen test set.',
  },
  print: {
    id: 'testStudio.runner.print',
    defaultMessage: 'Print',
    description: 'Button of the Run Test Set form that prints the page.',
  },
  loadFailed: {
    id: 'testStudio.runner.loadFailed',
    defaultMessage: 'Failed to load test sets: {error}',
    description:
      'Error in the Run Test Set form when the list of test sets could not load. {error} is the error message, often in English.',
  },
  selectTestSetError: {
    id: 'testStudio.runner.selectTestSetError',
    defaultMessage: 'Please select a test set',
    description: 'Error in the Run Test Set form when Run Test is pressed with no test set chosen.',
  },
  filesNotPositive: {
    id: 'testStudio.runner.filesNotPositive',
    defaultMessage: 'Number of files must be a positive integer',
    description: 'Error in the Run Test Set form when the Number of Files field does not hold a whole number above zero.',
  },
  filesTooMany: {
    id: 'testStudio.runner.filesTooMany',
    defaultMessage: 'Number of files cannot exceed {max} (total files in test set)',
    description:
      'Error in the Run Test Set form when the Number of Files is larger than the test set. {max} is the number of files in the set.',
  },
  selectTestSetReason: {
    id: 'testStudio.runner.selectTestSetReason',
    defaultMessage: 'Select a test set',
    description: 'Tooltip of the disabled Run Test button when no test set is chosen.',
  },
  noDocuments: {
    id: 'testStudio.runner.noDocuments',
    defaultMessage: 'This test set has no documents',
    description:
      'Tooltip of the disabled Run Test button, and placeholder of the Number of Files field, when the chosen test set holds no documents.',
  },
  testSetOption: {
    id: 'testStudio.runner.testSetOption',
    defaultMessage: '{name} - {count, plural, one {# file} other {# files}}',
    description: 'An option of the Select Test Set list. {name} is the test set name; {count} the number of files in it.',
  },
  testSetOptionWithPattern: {
    id: 'testStudio.runner.testSetOptionWithPattern',
    defaultMessage: '{name} ({pattern}) - {count, plural, one {# file} other {# files}}',
    description:
      'An option of the Select Test Set list for a set built from a file pattern. {name} is the test set name; {pattern} the file pattern, such as invoices/*.pdf; {count} the number of files in it.',
  },
  pattern: {
    id: 'testStudio.runner.pattern',
    defaultMessage: 'Pattern: {pattern}',
    description:
      'Second line of an option of the Select Test Set list for a set built from a file pattern. {pattern} is the file pattern, such as invoices/*.pdf.',
  },
  uploadedTestSet: {
    id: 'testStudio.runner.uploadedTestSet',
    defaultMessage: 'Uploaded test set',
    description: 'Second line of an option of the Select Test Set list for a set whose files were uploaded.',
  },
  testSetLabel: {
    id: 'testStudio.runner.testSet.label',
    defaultMessage: 'Select Test Set',
    description: 'Label of the test set field of the Run Test Set form.',
  },
  testSetDescription: {
    id: 'testStudio.runner.testSet.description',
    defaultMessage: 'Choose an existing test set to run',
    description: 'Help text under the Select Test Set label of the Run Test Set form.',
  },
  testSetPlaceholder: {
    id: 'testStudio.runner.testSet.placeholder',
    defaultMessage: 'Choose a test set...',
    description: 'Placeholder of the test set field of the Run Test Set form.',
  },
  testSetsLoading: {
    id: 'testStudio.runner.testSet.loading',
    defaultMessage: 'Loading test sets...',
    description: 'Shown in the test set list of the Run Test Set form while it loads.',
  },
  testSetsEmpty: {
    id: 'testStudio.runner.testSet.empty',
    defaultMessage: 'No test sets available',
    description: 'Shown in the test set list of the Run Test Set form when there is no test set to run.',
  },
  versionLabel: {
    id: 'testStudio.runner.version.label',
    defaultMessage: 'Test set version',
    description: 'Label of the field of the Run Test Set form that picks which labels of the test set the run scores against.',
  },
  versionDescription: {
    id: 'testStudio.runner.version.description',
    defaultMessage:
      'Defaults to the set’s current labels, including any annotation in progress. Pin a published version to score exactly the labels it preserved — that is how two runs of the same set stay comparable once its ground truth has moved.',
    description: 'Help text under the Test set version label of the Run Test Set form.',
  },
  currentLabels: {
    id: 'testStudio.runner.version.currentLabels',
    defaultMessage: 'Current labels',
    description: 'First option of the Test set version field of the Run Test Set form, the default: score the set’s current labels.',
  },
  currentLabelsDescription: {
    id: 'testStudio.runner.version.currentLabelsDescription',
    defaultMessage: 'Including any annotation in progress',
    description: 'Second line of the Current labels option of the Test set version field.',
  },
  noStoredLabels: {
    id: 'testStudio.runner.version.noStoredLabels',
    defaultMessage: 'No stored labels — a run pinned here scores the current labels',
    description:
      'Warning on an option of the Test set version field for a published version that has no labels stored, so a run pinned to it scores the set’s current labels instead.',
  },
  profileLabel: {
    id: 'testStudio.runner.profile.label',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the configuration profile field of the Run Test Set form.',
  },
  profileDescription: {
    id: 'testStudio.runner.profile.description',
    defaultMessage: 'Select which configuration profile to use for processing these test documents',
    description: 'Help text under the Configuration Profile label of the Run Test Set form.',
  },
  profilesLoading: {
    id: 'testStudio.runner.profile.loading',
    defaultMessage: 'Loading profiles...',
    description: 'Placeholder and loading text of the configuration profile field of the Run Test Set form while the profiles load.',
  },
  profilePlaceholder: {
    id: 'testStudio.runner.profile.placeholder',
    defaultMessage: 'Select configuration profile',
    description: 'Placeholder of the configuration profile field of the Run Test Set form.',
  },
  revisionDescription: {
    id: 'testStudio.runner.revision.description',
    defaultMessage:
      'Defaults to the profile’s current configuration. Pick an earlier revision to score exactly what it recorded — that is how two runs of the same profile stay comparable.',
    description: 'Help text under the Configuration revision label of the Run Test Set form.',
  },
  filesLabel: {
    id: 'testStudio.runner.files.label',
    defaultMessage: 'Number of Files',
    description: 'Label of the field of the Run Test Set form that limits how many files of the test set the run processes.',
  },
  filesHintNoSet: {
    id: 'testStudio.runner.files.hintNoSet',
    defaultMessage: 'Optional: Limit the number of files to process. Choose a test set to see its maximum.',
    description: 'Help text under the Number of Files label of the Run Test Set form before a test set is chosen.',
  },
  filesHintMax: {
    id: 'testStudio.runner.files.hintMax',
    defaultMessage: 'Optional: Limit the number of files to process (max: {max})',
    description: 'Help text under the Number of Files label of the Run Test Set form. {max} is the number of files in the chosen test set.',
  },
  filesHint: {
    id: 'testStudio.runner.files.hint',
    defaultMessage: 'Optional: Limit the number of files to process.',
    description: 'Help text under the Number of Files label of the Run Test Set form when the chosen test set has no files.',
  },
  filesPlaceholderNoSet: {
    id: 'testStudio.runner.files.placeholderNoSet',
    defaultMessage: 'Select a test set first',
    description: 'Placeholder of the Number of Files field of the Run Test Set form before a test set is chosen.',
  },
  filesPlaceholder: {
    id: 'testStudio.runner.files.placeholder',
    defaultMessage: 'Enter 1-{max}',
    description: 'Placeholder of the Number of Files field of the Run Test Set form. {max} is the number of files in the chosen test set.',
  },
  contextLabel: {
    id: 'testStudio.runner.context.label',
    defaultMessage: 'Context',
    description: 'Label of the free-text note of the Run Test Set form, saved with the run and shown in the list of test runs.',
  },
  contextDescription: {
    id: 'testStudio.runner.context.description',
    defaultMessage: 'Optional context information for this test run',
    description: 'Help text under the Context label of the Run Test Set form.',
  },
  contextTooLong: {
    id: 'testStudio.runner.context.tooLong',
    defaultMessage: 'Context cannot exceed 500 characters',
    description: 'Error under the Context field of the Run Test Set form when the note is longer than 500 characters.',
  },
  contextPlaceholder: {
    id: 'testStudio.runner.context.placeholder',
    defaultMessage: 'Enter context information...',
    description: 'Placeholder of the Context field of the Run Test Set form.',
  },
});

interface ActiveTestRun {
  testRunId: string;
  testSetName: string;
  startTime: Date;
}

interface TestSetData {
  id: string;
  name: string;
  filePattern?: string;
  fileCount: number;
  status: string;
  /** Config profile this test set declares for itself (optional). */
  configVersion?: string | null;
}

interface TestRunnerProps {
  onTestStart: (testRunId: string, testSetName: string, context: string, filesCount: number, configVersion?: string) => void;
  onTestComplete: (testRunId: string) => void;
  activeTestRuns: ActiveTestRun[];
}

const TestRunner = ({
  onTestStart,
  onTestComplete: _onTestComplete,
  activeTestRuns: _activeTestRuns,
}: TestRunnerProps): React.JSX.Element => {
  const intl = useIntl();
  const [testSets, setTestSets] = useState<TestSetData[]>([]);
  const [testSetsLoading, setTestSetsLoading] = useState(true);
  const [selectedTestSet, setSelectedTestSet] = useState<SelectProps.Option | null>(null);
  const [selectedVersion, setSelectedVersion] = useState<SelectProps.Option | null>(null);
  // null = the profile's current configuration. Pinning an explicit revision is
  // what makes two runs of the same profile comparable.
  const [selectedRevision, setSelectedRevision] = useState<number | null>(null);
  /**
   * Which labels to score against. Null is the set's current labels, including any
   * annotation in progress — the loop the review-effort panel invites. A number pins a
   * published version, the counterpart of pinning a configuration revision above:
   * both are what make two runs comparable once the thing they measure has moved.
   */
  const [testSetVersions, setTestSetVersions] = useState<TestSetVersionOption[]>([]);
  const [selectedTestSetVersion, setSelectedTestSetVersion] = useState<number | null>(null);

  useEffect(() => {
    setSelectedTestSetVersion(null);
    setTestSetVersions([]);
    const id = selectedTestSet?.value;
    if (!id) return;
    let cancelled = false;
    (async () => {
      try {
        const result = (await client.graphql({ query: getTestSetVersions, variables: { testSetId: id } })) as {
          data?: { getTestSetVersions?: (Partial<TestSetVersionOption> | null)[] | null };
        };
        if (cancelled) return;
        const versions = (result.data?.getTestSetVersions ?? [])
          .filter((v): v is TestSetVersionOption => v?.version != null)
          .sort((a, b) => b.version - a.version);
        setTestSetVersions(versions);
      } catch (err) {
        // The picker degrades to "current labels" only; a run is still possible.
        logger.debug('Could not load test set versions:', err);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectedTestSet?.value]);

  // Built in testSetVersionOptions.ts, which also explains why a version with no stored
  // labels is called out here rather than discovered in the copier's log after the run.
  // Their text is translated here; the rule's own strings are the English.
  const noStoredLabels = intl.formatMessage(messages.noStoredLabels);
  const versionOptionsForSet = testSetVersionOptions(testSetVersions).map((option) =>
    option.value === CURRENT_LABELS
      ? { ...option, label: intl.formatMessage(messages.currentLabels), description: intl.formatMessage(messages.currentLabelsDescription) }
      : { ...option, description: option.description?.replace(NO_STORED_LABELS, noStoredLabels) },
  );
  const selectedTestSetVersionOption =
    versionOptionsForSet.find((o) => o.value === (selectedTestSetVersion === null ? CURRENT_LABELS : String(selectedTestSetVersion))) ??
    versionOptionsForSet[0];
  const [numberOfFiles, setNumberOfFiles] = useState('');
  const [context, setContext] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  const { versions, loading: _versionsLoading, getVersionOptions } = useConfigurationVersions();
  const { isAdmin } = useUserRole();

  // Set default to active version (or first scoped version) when versions are loaded
  React.useEffect(() => {
    if (versions.length > 0 && !selectedVersion) {
      const versionOptions = getVersionOptions();
      const activeVersion = versions.find((v) => v.isActive);
      if (activeVersion) {
        const activeVersionOption = versionOptions.find((option) => option.value === activeVersion.versionName);
        if (activeVersionOption) {
          setSelectedVersion(activeVersionOption);
          return;
        }
      }
      // Fallback: select first available (scoped) version
      if (versionOptions.length > 0) {
        setSelectedVersion(versionOptions[0]);
      }
    }
  }, [versions, selectedVersion, getVersionOptions]);

  // Set default context when test set, version, or numberOfFiles changes
  React.useEffect(() => {
    if (selectedTestSet && selectedVersion) {
      const testSetData = testSets.find((ts) => ts.id === selectedTestSet.value);
      // The name (and pattern) without the option's file count. Read from the set rather than
      // the option label, which is translated.
      const testSetName = testSetData ? `${testSetData.name}${testSetData.filePattern ? ` (${testSetData.filePattern})` : ''}` : '';
      const versionName = selectedVersion.value; // Use value instead of label to avoid "(Active)"
      const totalFiles = testSetData?.fileCount || 0;
      const filesToProcess = numberOfFiles.trim() ? parseInt(numberOfFiles.trim(), 10) : totalFiles;
      // Saved with the run as its context and shown to every user of the list, whatever their
      // language, so it stays English like the rest of the stored run data.
      const defaultContext = `Test set: ${testSetName} using version (${versionName}) with ${filesToProcess} files`;
      setContext(defaultContext);
    }
  }, [selectedTestSet, selectedVersion, testSets, numberOfFiles]);

  const loadTestSets = async () => {
    try {
      console.log('TestRunner: Loading test sets...');
      const result = (await client.graphql({ query: getTestSets })) as GqlResult;
      console.log('TestRunner: GraphQL result:', result);
      const testSetsData = result.data.getTestSets || [];
      console.log('TestRunner: Test sets data:', testSetsData);
      setTestSets(testSetsData);
    } catch (err) {
      console.error('TestRunner: Failed to load test sets:', err);
      setError(intl.formatMessage(messages.loadFailed, { error: err instanceof Error ? err.message : String(err) }));
    } finally {
      setTestSetsLoading(false);
    }
  };

  React.useEffect(() => {
    loadTestSets();
  }, []);

  const handleRunTest = async () => {
    if (!selectedTestSet) {
      setError(intl.formatMessage(messages.selectTestSetError));
      return;
    }

    // Get the selected test set data to validate numberOfFiles
    const testSetData = testSets.find((ts) => ts.id === selectedTestSet.value);
    const maxFiles = testSetData?.fileCount || 0;

    let _filesToProcess = maxFiles;
    if (numberOfFiles.trim()) {
      const numFiles = parseInt(numberOfFiles.trim(), 10);
      if (isNaN(numFiles) || numFiles <= 0) {
        setError(intl.formatMessage(messages.filesNotPositive));
        return;
      }
      if (numFiles > maxFiles) {
        setError(intl.formatMessage(messages.filesTooMany, { max: maxFiles }));
        return;
      }
      _filesToProcess = numFiles;
    }

    setLoading(true);
    try {
      const input = {
        testSetId: selectedTestSet.value ?? '',
        ...(context && { context }),
        ...(numberOfFiles.trim() && { numberOfFiles: parseInt(numberOfFiles.trim(), 10) }),
        ...(selectedVersion && { configVersion: selectedVersion.value }),
        ...(selectedRevision !== null && { configRevision: selectedRevision }),
        ...(selectedTestSetVersion !== null && { testSetVersion: selectedTestSetVersion }),
      };
      console.log('TestRunner: Starting test run with input:', input);

      const result = (await client.graphql({
        query: startTestRun,
        variables: { input },
      })) as GqlResult;

      console.log('TestRunner: GraphQL result:', result);

      if (!result?.data?.startTestRun) {
        throw new Error('No response data from startTestRun mutation');
      }

      logger.info('Test run started:', result.data.startTestRun);
      onTestStart(
        result.data.startTestRun.testRunId,
        result.data.startTestRun.testSetName,
        context,
        result.data.startTestRun.filesCount,
        selectedVersion?.value,
      );
      setError('');
    } catch (err) {
      logger.error('Failed to start test run:', err);
      const errObj = err as { message?: string; errors?: { message: string }[]; networkError?: unknown; graphQLErrors?: unknown };
      console.error('TestRunner: Error details:', {
        message: errObj.message,
        errors: errObj.errors,
        networkError: errObj.networkError,
        graphQLErrors: errObj.graphQLErrors,
      });

      setError(getErrorMessage(err));
    } finally {
      setLoading(false);
    }
  };

  // A set with no documents cannot be run; the server refuses it too, but a
  // disabled button says so before the attempt.
  const selectedFileCount = selectedTestSet ? (testSets.find((ts) => ts.id === selectedTestSet.value)?.fileCount ?? 0) : 0;
  const runDisabledReason = !selectedTestSet
    ? intl.formatMessage(messages.selectTestSetReason)
    : selectedFileCount === 0
      ? intl.formatMessage(messages.noDocuments)
      : undefined;

  const testSetOptions = testSets
    .filter((testSet) => testSet.status === 'COMPLETED')
    .map((testSet) => ({
      label: testSet.filePattern
        ? intl.formatMessage(messages.testSetOptionWithPattern, {
            name: testSet.name,
            pattern: testSet.filePattern,
            count: testSet.fileCount,
          })
        : intl.formatMessage(messages.testSetOption, { name: testSet.name, count: testSet.fileCount }),
      value: testSet.id,
      description: testSet.filePattern
        ? intl.formatMessage(messages.pattern, { pattern: testSet.filePattern })
        : intl.formatMessage(messages.uploadedTestSet),
    }));

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={intl.formatMessage(messages.description)}
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <span title={runDisabledReason}>
                <Button variant="primary" onClick={handleRunTest} loading={loading} disabled={Boolean(runDisabledReason)}>
                  <FormattedMessage {...messages.runTest} />
                </Button>
              </span>
              <Button onClick={handlePrint} iconName={'print' as unknown as IconProps.Name}>
                <FormattedMessage {...messages.print} />
              </Button>
            </SpaceBetween>
          }
        >
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" dismissible onDismiss={() => setError('')}>
            {error}
          </Alert>
        )}

        <FormField label={intl.formatMessage(messages.testSetLabel)} description={intl.formatMessage(messages.testSetDescription)}>
          <Select
            selectedOption={selectedTestSet}
            onChange={({ detail }) => {
              setSelectedTestSet(detail.selectedOption);
              setNumberOfFiles(''); // Reset numberOfFiles when test set changes
              // Auto-select the configuration profile for the chosen test set, in
              // priority order:
              //
              //   1. `configVersion` declared ON the test set record. Lets a test
              //      set name its own config explicitly — required for test sets
              //      deployed by an extension, whose preset profiles the Feature
              //      Platform names after the feature id, which need not equal
              //      the test set id.
              //   2. A configuration profile whose name EQUALS the test set id. The
              //      convention the stack-managed benchmark sets rely on
              //      (e.g. "fake-w2", "docsplit").
              //   3. The active version — nothing specific applies.
              //
              // A declared version that isn't in the dropdown (deleted, or out of
              // the caller's config-version scope) falls through to 2 then 3
              // rather than leaving the field empty.
              const testSetData = testSets.find((ts) => ts.id === detail.selectedOption.value);
              const versionOptions = getVersionOptions();
              for (const candidate of [testSetData?.configVersion, testSetData?.id]) {
                if (!candidate) continue;
                const matchOption = versionOptions.find((opt) => opt.value === candidate);
                if (matchOption) {
                  setSelectedVersion(matchOption);
                  return;
                }
              }
              const activeVersion = versions.find((v) => v.isActive);
              const activeOption = activeVersion ? versionOptions.find((opt) => opt.value === activeVersion.versionName) : null;
              setSelectedVersion(activeOption ?? versionOptions[0] ?? null);
            }}
            options={testSetOptions}
            placeholder={intl.formatMessage(messages.testSetPlaceholder)}
            statusType={testSetsLoading ? 'loading' : 'finished'}
            loadingText={intl.formatMessage(messages.testSetsLoading)}
            empty={intl.formatMessage(messages.testSetsEmpty)}
          />
        </FormField>

        <FormField label={intl.formatMessage(messages.versionLabel)} description={intl.formatMessage(messages.versionDescription)}>
          <Select
            selectedOption={selectedTestSetVersionOption}
            onChange={({ detail }) =>
              setSelectedTestSetVersion(detail.selectedOption.value === CURRENT_LABELS ? null : Number(detail.selectedOption.value))
            }
            options={versionOptionsForSet}
            disabled={loading || !selectedTestSet}
          />
        </FormField>

        <FormField label={intl.formatMessage(messages.profileLabel)} description={intl.formatMessage(messages.profileDescription)}>
          <Select
            selectedOption={selectedVersion}
            onChange={({ detail }) => setSelectedVersion(detail.selectedOption)}
            options={getVersionOptions()}
            placeholder={intl.formatMessage(versions.length === 0 ? messages.profilesLoading : messages.profilePlaceholder)}
            disabled={loading || versions.length === 0}
            loadingText={intl.formatMessage(messages.profilesLoading)}
          />
        </FormField>

        <ConfigRevisionSelector
          profileName={selectedVersion?.value}
          value={selectedRevision}
          onChange={setSelectedRevision}
          description={intl.formatMessage(messages.revisionDescription)}
          disabled={loading}
          // Another revision of a profile the user may not write is Admin-only to
          // run (ConfigurationManager.revision_run_refusal), so it is not offered.
          currentOnly={
            !mayWriteProfile(
              versions.find((v) => v.versionName === selectedVersion?.value),
              isAdmin,
            )
          }
        />

        <FormField
          label={intl.formatMessage(messages.filesLabel)}
          // 'max: 0' before a set is chosen reads as a hard limit of zero, i.e.
          // "you cannot run this" — when in fact no maximum is known yet.
          description={(() => {
            if (!selectedTestSet) return intl.formatMessage(messages.filesHintNoSet);
            const fileCount = testSets.find((ts) => ts.id === selectedTestSet.value)?.fileCount;
            return fileCount ? intl.formatMessage(messages.filesHintMax, { max: fileCount }) : intl.formatMessage(messages.filesHint);
          })()}
        >
          <Input
            value={numberOfFiles}
            onChange={({ detail }) => {
              const value = detail.value;
              const maxFiles = selectedTestSet ? testSets.find((ts) => ts.id === selectedTestSet.value)?.fileCount || 0 : 0;

              // Allow empty value
              if (value === '') {
                setNumberOfFiles('');
                return;
              }

              // Only allow digits (reject any non-digit characters)
              if (!/^\d+$/.test(value)) {
                return; // Don't update state if invalid characters
              }

              // Check range
              const num = parseInt(value, 10);
              if (num > 0 && num <= maxFiles) {
                setNumberOfFiles(value);
              }
              // If number is too large, don't update the state (prevents typing)
            }}
            placeholder={
              !selectedTestSet
                ? intl.formatMessage(messages.filesPlaceholderNoSet)
                : selectedFileCount > 0
                  ? intl.formatMessage(messages.filesPlaceholder, { max: selectedFileCount })
                  : intl.formatMessage(messages.noDocuments)
            }
            disabled={!selectedTestSet || selectedFileCount === 0}
            type="text"
            inputMode="numeric"
          />
        </FormField>

        <FormField
          label={intl.formatMessage(messages.contextLabel)}
          description={intl.formatMessage(messages.contextDescription)}
          errorText={context && context.length > 500 ? intl.formatMessage(messages.contextTooLong) : ''}
        >
          <Textarea
            value={context}
            onChange={({ detail }) => setContext(detail.value)}
            placeholder={intl.formatMessage(messages.contextPlaceholder)}
            rows={2}
            invalid={!!context && context.length > 500}
          />
        </FormField>
      </SpaceBetween>
    </Container>
  );
};

export default TestRunner;
