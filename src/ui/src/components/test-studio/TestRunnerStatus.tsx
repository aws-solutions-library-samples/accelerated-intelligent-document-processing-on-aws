// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect } from 'react';
import { Badge, Box, Button, SpaceBetween } from '@cloudscape-design/components';
import type { BadgeProps } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { generateClient } from '../../api/client-shim';
import { getTestRunStatus } from '../../graphql/generated';
import TestRunStatusLabel from './TestRunStatusLabel';
import { colorTextBodySecondary } from '@cloudscape-design/design-tokens';

const client = generateClient();

const messages = defineMessages<{
  loading: NoMessageValues;
  queuedFiles: { readonly completed: number; readonly total: number };
  completedFiles: { readonly completed: number; readonly total: number };
  processingFiles: { readonly count: number };
  processedFiles: { readonly completed: number; readonly total: number };
  evaluatingFiles: { readonly count: number };
  failedFiles: { readonly count: number };
  files: { readonly completed: number; readonly total: number };
  abort: NoMessageValues;
}>({
  loading: {
    id: 'testStudio.runnerStatus.loading',
    defaultMessage: 'Loading...',
    description: 'Shown in the Status column of the Test Studio list of test runs while the status of a running test run loads.',
  },
  queuedFiles: {
    id: 'testStudio.runnerStatus.queuedFiles',
    defaultMessage: '{completed}/{total} files (queued)',
    description:
      'Progress line under the status of a queued test run. {completed} is the number of files done; {total} the number of files in the run.',
  },
  completedFiles: {
    id: 'testStudio.runnerStatus.completedFiles',
    defaultMessage: '{completed}/{total} completed',
    description:
      'Progress line under the status of a test run. {completed} is the number of files done; {total} the number of files in the run.',
  },
  processingFiles: {
    id: 'testStudio.runnerStatus.processingFiles',
    defaultMessage: '{count} processing',
    description: 'Progress line under the status of a running test run. {count} is the number of files still being processed.',
  },
  processedFiles: {
    id: 'testStudio.runnerStatus.processedFiles',
    defaultMessage: '{completed}/{total} processed',
    description:
      'Progress line under the status of a test run being evaluated. {completed} is the number of files processed; {total} the number of files in the run.',
  },
  evaluatingFiles: {
    id: 'testStudio.runnerStatus.evaluatingFiles',
    defaultMessage: '{count} evaluating',
    description:
      'Progress line under the status of a test run being evaluated. {count} is the number of files being scored against the labels.',
  },
  failedFiles: {
    id: 'testStudio.runnerStatus.failedFiles',
    defaultMessage: '{count} failed',
    description: 'Progress line under the status of a finished test run. {count} is the number of files that failed.',
  },
  files: {
    id: 'testStudio.runnerStatus.files',
    defaultMessage: '{completed}/{total} files',
    description:
      'Progress line under the status of a finished test run with no failures. {completed} is the number of files done; {total} the number of files in the run.',
  },
  abort: {
    id: 'testStudio.runnerStatus.abort',
    defaultMessage: 'Abort',
    description: 'Link button beside the status of a queued or running test run that stops it, after a confirmation.',
  },
});

interface TestRunStatusData {
  status: string;
  progress: number;
  completedFiles: number;
  filesCount: number;
  evaluatingFiles: number;
  failedFiles: number;
}

interface TestRunnerStatusProps {
  testRunId?: string | null;
  createdAt?: string | null;
  onComplete?: (() => void) | null;
  onAbort?: (() => void) | null;
}

const MAX_POLL_AGE_MS = 2 * 60 * 60 * 1000; // 2 hours

const TestRunnerStatus = ({
  testRunId = null,
  createdAt = null,
  onComplete = null,
  onAbort = null,
}: TestRunnerStatusProps): React.JSX.Element => {
  const intl = useIntl();
  const [testRunStatus, setTestRunStatus] = useState<TestRunStatusData | null>(null);

  useEffect(() => {
    if (!testRunId) return undefined;

    const isStale = createdAt ? Date.now() - new Date(createdAt).getTime() > MAX_POLL_AGE_MS : false;

    const fetchStatus = async () => {
      try {
        const result = await client.graphql({ query: getTestRunStatus, variables: { testRunId } });
        const status = (result as { data?: { getTestRunStatus?: TestRunStatusData } })?.data?.getTestRunStatus;

        if (!status) {
          console.error('No status data returned for test run:', testRunId);
          return;
        }

        setTestRunStatus(status);

        // Stop polling when test run reaches a terminal state
        if (
          (status.status === 'COMPLETE' ||
            status.status === 'PARTIAL_COMPLETE' ||
            status.status === 'FAILED' ||
            status.status === 'ABORTED') &&
          onComplete
        ) {
          onComplete();
        }
      } catch (error) {
        console.error('Error fetching test status:', error);
      }
    };

    fetchStatus();

    if (isStale) return undefined;

    const interval = setInterval(fetchStatus, 5000);
    return () => clearInterval(interval);
  }, [testRunId, createdAt, onComplete]);

  if (!testRunStatus) return <span>{intl.formatMessage(messages.loading)}</span>;

  const getStatusColor = (status: string): string => {
    const colors: Record<string, string> = {
      QUEUED: 'grey',
      RUNNING: 'blue',
      EVALUATING: 'blue',
      COMPLETE: 'green',
      PARTIAL_COMPLETE: 'yellow',
      FAILED: 'red',
      ABORTED: 'red',
    };
    return colors[status] || 'grey';
  };

  const getProgressDetails = (): string[] => {
    const { completedFiles, filesCount, evaluatingFiles, failedFiles, status } = testRunStatus;
    const completed = completedFiles || 0;
    const total = filesCount || 0;
    const evaluating = evaluatingFiles || 0;
    const failed = failedFiles || 0;
    const processing = Math.max(0, total - completed - evaluating - failed);

    const parts = [];

    if (status === 'QUEUED') {
      parts.push(intl.formatMessage(messages.queuedFiles, { completed, total }));
    } else if (status === 'RUNNING') {
      parts.push(intl.formatMessage(messages.completedFiles, { completed, total }));
      if (processing > 0) {
        parts.push(intl.formatMessage(messages.processingFiles, { count: processing }));
      }
    } else if (status === 'EVALUATING') {
      parts.push(intl.formatMessage(messages.processedFiles, { completed, total }));
      parts.push(intl.formatMessage(messages.evaluatingFiles, { count: evaluating }));
    } else {
      if (failed > 0) {
        parts.push(intl.formatMessage(messages.completedFiles, { completed, total }));
        parts.push(intl.formatMessage(messages.failedFiles, { count: failed }));
      } else {
        parts.push(intl.formatMessage(messages.files, { completed, total }));
      }
    }

    return parts;
  };

  const abortableStatuses = ['QUEUED', 'RUNNING'];
  const showAbortButton = onAbort && abortableStatuses.includes(testRunStatus.status);

  return (
    <SpaceBetween direction="horizontal" size="xs">
      <Box>
        <Badge color={getStatusColor(testRunStatus.status) as BadgeProps['color']}>
          <TestRunStatusLabel status={testRunStatus.status} />
        </Badge>
        <div style={{ marginTop: '4px' }}>
          {getProgressDetails().map((detail) => (
            <div key={detail} style={{ fontSize: '0.9em', color: colorTextBodySecondary }}>
              ▸ {detail}
            </div>
          ))}
        </div>
      </Box>
      {showAbortButton && (
        <Button iconName="status-stopped" variant="inline-link" onClick={onAbort}>
          {intl.formatMessage(messages.abort)}
        </Button>
      )}
    </SpaceBetween>
  );
};

export default TestRunnerStatus;
