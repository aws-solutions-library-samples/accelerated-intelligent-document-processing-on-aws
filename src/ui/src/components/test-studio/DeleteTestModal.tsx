// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { Modal, Box, SpaceBetween, Button } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

interface DeleteTestItem {
  testRunId?: string;
  testSetName?: string;
  name?: string;
  id?: string;
  filePattern?: string;
}

interface DeleteTestModalProps {
  visible: boolean;
  onDismiss: () => void;
  onConfirm: () => void;
  selectedItems: DeleteTestItem[];
  itemType: 'testRun' | 'testSet';
  loading?: boolean;
}

const messages = defineMessages<{
  header: NoMessageValues;
  cancel: NoMessageValues;
  delete: NoMessageValues;
  confirmRuns: { readonly count: number };
  confirmSets: { readonly count: number };
  unknownItem: NoMessageValues;
}>({
  header: {
    id: 'testStudio.deleteTestModal.header',
    defaultMessage: 'Confirm Delete',
    description: 'Title of the dialog that confirms deleting the test runs selected on the Test Studio results list.',
  },
  cancel: {
    id: 'testStudio.deleteTestModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the delete dialog of Test Studio without deleting anything.',
  },
  delete: {
    id: 'testStudio.deleteTestModal.delete',
    defaultMessage: 'Delete',
    description: 'Primary button of the delete dialog of Test Studio: deletes the items it lists. Short.',
  },
  confirmRuns: {
    id: 'testStudio.deleteTestModal.confirmRuns',
    defaultMessage:
      '{count, plural, one {Are you sure you want to delete the following test run?} other {Are you sure you want to delete the following test runs?}}',
    description: 'Question above the list of test runs in the delete dialog of the Test Studio results list. {count} is how many it lists.',
  },
  confirmSets: {
    id: 'testStudio.deleteTestModal.confirmSets',
    defaultMessage:
      '{count, plural, one {Are you sure you want to delete the following test set?} other {Are you sure you want to delete the following test sets?}}',
    description: 'Question above the list of test sets in the delete dialog of Test Studio. {count} is how many it lists.',
  },
  unknownItem: {
    id: 'testStudio.deleteTestModal.unknownItem',
    defaultMessage: 'Unknown',
    description: 'Stand-in name in the list of the Test Studio delete dialog for an item that has no id and no name.',
  },
});

const DeleteTestModal = ({
  visible,
  onDismiss,
  onConfirm,
  selectedItems,
  itemType,
  loading = false,
}: DeleteTestModalProps): React.JSX.Element => {
  const intl = useIntl();
  const itemCount = selectedItems.length;

  const getItemDisplay = (item: DeleteTestItem): React.JSX.Element => {
    if (itemType === 'testRun') {
      return (
        <>
          <strong>{item.testRunId}</strong> ({item.testSetName})
        </>
      );
    }
    if (itemType === 'testSet') {
      return (
        <>
          <strong>{item.name}</strong> ({item.filePattern})
        </>
      );
    }
    return <strong>{item.id || item.name || intl.formatMessage(messages.unknownItem)}</strong>;
  };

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
            <Button variant="primary" loading={loading} onClick={onConfirm}>
              <FormattedMessage {...messages.delete} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <Box>
        <div>
          <FormattedMessage {...(itemType === 'testSet' ? messages.confirmSets : messages.confirmRuns)} values={{ count: itemCount }} />
        </div>
        <ul style={{ marginTop: '10px' }}>
          {selectedItems.map((item) => (
            <li key={item.testRunId || item.id || item.name}>{getItemDisplay(item)}</li>
          ))}
        </ul>
      </Box>
    </Modal>
  );
};

export default DeleteTestModal;
