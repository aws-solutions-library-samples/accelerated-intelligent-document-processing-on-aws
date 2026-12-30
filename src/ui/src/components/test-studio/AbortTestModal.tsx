// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Modal, Box, SpaceBetween, Button, Alert } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { useTestRunStatusLabel } from './TestRunStatusLabel';

interface AbortTestItem {
  testRunId: string;
  testSetName?: string;
  status: string;
}

interface AbortTestModalProps {
  visible: boolean;
  onDismiss: () => void;
  onConfirm: () => void;
  selectedItems: AbortTestItem[];
  loading?: boolean;
}

const messages = defineMessages<{
  header: NoMessageValues;
  cancel: NoMessageValues;
  abort: NoMessageValues;
  abortCount: { readonly count: number };
  someNotAbortable: { readonly count: number; readonly queued: string; readonly running: string };
  confirm: { readonly count: number };
  workflowsStop: NoMessageValues;
  noneAbortable: { readonly queued: string; readonly running: string };
}>({
  header: {
    id: 'testStudio.abortTestModal.header',
    defaultMessage: 'Abort Test Runs',
    description: 'Title of the dialog that confirms aborting the test runs selected on the Test Studio results list.',
  },
  cancel: {
    id: 'testStudio.abortTestModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the abort dialog of the Test Studio results list without aborting anything.',
  },
  abort: {
    id: 'testStudio.abortTestModal.abort',
    defaultMessage: 'Abort',
    description:
      'Primary button of the abort dialog of the Test Studio results list, shown disabled when none of the selected runs can be aborted. Short.',
  },
  abortCount: {
    id: 'testStudio.abortTestModal.abortCount',
    defaultMessage: 'Abort ({count, number})',
    description:
      'Primary button of the abort dialog of the Test Studio results list: aborts the runs listed in the dialog. {count} is how many will be aborted. Short.',
  },
  someNotAbortable: {
    id: 'testStudio.abortTestModal.someNotAbortable',
    defaultMessage:
      '{count, plural, one {# test run cannot be aborted (only {queued} or {running} test runs can be aborted).} other {# test runs cannot be aborted (only {queued} or {running} test runs can be aborted).}}',
    description:
      'Warning in the abort dialog of the Test Studio results list when some selected runs have already finished. {count} is how many cannot be aborted. {queued} and {running} are the two run statuses that can be aborted, as the Status column shows them.',
  },
  confirm: {
    id: 'testStudio.abortTestModal.confirm',
    defaultMessage:
      '{count, plural, one {Are you sure you want to abort the following test run?} other {Are you sure you want to abort the following test runs?}}',
    description:
      'Question above the list of runs in the abort dialog of the Test Studio results list. {count} is how many runs the list holds.',
  },
  workflowsStop: {
    id: 'testStudio.abortTestModal.workflowsStop',
    defaultMessage: 'This will stop all running document workflows. Completed documents will be preserved.',
    description: 'Note under the list of runs in the abort dialog of the Test Studio results list: what aborting does to the documents.',
  },
  noneAbortable: {
    id: 'testStudio.abortTestModal.noneAbortable',
    defaultMessage: 'None of the selected test runs can be aborted. Only test runs with status {queued} or {running} can be aborted.',
    description:
      'Error in the abort dialog of the Test Studio results list when every selected run has already finished. {queued} and {running} are the two run statuses that can be aborted, as the Status column shows them.',
  },
});

const AbortTestModal = ({ visible, onDismiss, onConfirm, selectedItems, loading = false }: AbortTestModalProps): React.JSX.Element => {
  const intl = useIntl();
  const statusLabel = useTestRunStatusLabel();

  // Check if any selected items cannot be aborted
  const abortableStatuses = ['QUEUED', 'RUNNING'];
  const nonAbortableItems = selectedItems.filter((item) => !abortableStatuses.includes(item.status));
  const abortableItems = selectedItems.filter((item) => abortableStatuses.includes(item.status));
  const statuses = { queued: statusLabel('QUEUED'), running: statusLabel('RUNNING') };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={intl.formatMessage(messages.header)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button variant="primary" loading={loading} onClick={onConfirm} disabled={abortableItems.length === 0}>
              {abortableItems.length > 0 ? (
                <FormattedMessage {...messages.abortCount} values={{ count: abortableItems.length }} />
              ) : (
                <FormattedMessage {...messages.abort} />
              )}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {nonAbortableItems.length > 0 && (
          <Alert type="warning">
            <FormattedMessage {...messages.someNotAbortable} values={{ count: nonAbortableItems.length, ...statuses }} />
          </Alert>
        )}

        {abortableItems.length > 0 && (
          <Box>
            <div>
              <FormattedMessage {...messages.confirm} values={{ count: abortableItems.length }} />
            </div>
            <ul style={{ marginTop: '10px' }}>
              {abortableItems.map((item) => (
                <li key={item.testRunId}>
                  <strong>{item.testRunId}</strong> ({item.testSetName}) - {statusLabel(item.status)}
                </li>
              ))}
            </ul>
            <Box variant="p" color="text-status-info" margin={{ top: 's' }}>
              <FormattedMessage {...messages.workflowsStop} />
            </Box>
          </Box>
        )}

        {abortableItems.length === 0 && (
          <Alert type="error">
            <FormattedMessage {...messages.noneAbortable} values={statuses} />
          </Alert>
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default AbortTestModal;
