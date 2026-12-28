// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * RemoveDocumentsModal — confirm dropping the selected documents from a test set's
 * working draft. Names what is deleted (the file and every label it carries),
 * what is not (published versions), and says when the set will be left empty.
 */

import React from 'react';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';
import { Alert, Box, Button, Modal, SpaceBetween } from '@cloudscape-design/components';
import type { TestSetDocumentItem } from './TestSetDetail';

const messages = defineMessages<{
  header: { readonly count: number };
  cancel: NoMessageValues;
  confirm: { readonly count: number };
  body: { readonly count: number };
  more: { readonly count: number };
  reviewedWarning: { readonly reviewed: number };
  emptiesSet: NoMessageValues;
}>({
  header: {
    id: 'testStudio.removeDocuments.header',
    defaultMessage: 'Remove {count, plural, one {# document} other {# documents}}',
    description:
      "Header of the dialog, opened from a test set's page, that removes the selected documents. {count} is how many are selected.",
  },
  cancel: {
    id: 'testStudio.removeDocuments.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Remove documents dialog: closes it without removing anything. Short.',
  },
  confirm: {
    id: 'testStudio.removeDocuments.confirm',
    defaultMessage: 'Remove {count, plural, one {# document} other {# documents}}',
    description: 'Confirm button of the Remove documents dialog. {count} is how many documents it removes. Short.',
  },
  body: {
    id: 'testStudio.removeDocuments.body',
    defaultMessage:
      'Removes {count, plural, one {this document} other {these # documents}} from the test set: the file and every label it carries are deleted. Versions you have already published are not affected.',
    description:
      'Body of the Remove documents dialog: what removing does. {count} is how many documents are selected (at least one; the dialog does not open without a selection).',
  },
  more: {
    id: 'testStudio.removeDocuments.more',
    defaultMessage: '+ {count, number} more',
    description: 'Last line of the list of documents in the Remove documents dialog, after the first ten names: {count} more are selected.',
  },
  reviewedWarning: {
    id: 'testStudio.removeDocuments.reviewedWarning',
    defaultMessage:
      '{reviewed, plural, one {# of these carries reviewed labels.} other {# of these carry reviewed labels.}} That review work cannot be recovered.',
    description: 'Warning in the Remove documents dialog: {reviewed} of the selected documents carry labels a person reviewed.',
  },
  emptiesSet: {
    id: 'testStudio.removeDocuments.emptiesSet',
    defaultMessage: 'This removes every document. The set stays, empty, and you can add documents to it later.',
    description: 'Note in the Remove documents dialog when the selection is every document of the set.',
  },
});

/** Names shown in full before the list collapses to a count. */
const MAX_LISTED = 10;

interface RemoveDocumentsModalProps {
  visible: boolean;
  documents: TestSetDocumentItem[];
  /** Documents the set will have once these are gone. */
  remaining: number;
  submitting: boolean;
  onDismiss: () => void;
  onConfirm: () => void;
}

const RemoveDocumentsModal = ({
  visible,
  documents,
  remaining,
  submitting,
  onDismiss,
  onConfirm,
}: RemoveDocumentsModalProps): React.JSX.Element => {
  const count = documents.length;
  const reviewed = documents.filter((d) => d.labelSource === 'reviewed-human').length;
  const listed = documents.slice(0, MAX_LISTED);
  const unlisted = count - listed.length;

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={<FormattedMessage {...messages.header} values={{ count }} />}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={submitting}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button variant="primary" iconName="remove" onClick={onConfirm} loading={submitting} disabled={count === 0}>
              <FormattedMessage {...messages.confirm} values={{ count }} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="s">
        <Box>
          <FormattedMessage {...messages.body} values={{ count }} />
        </Box>
        <ul style={{ margin: 0, paddingLeft: 20 }}>
          {listed.map((d) => (
            <li key={d.inputKey}>{d.objectKey}</li>
          ))}
          {unlisted > 0 && (
            <li>
              <Box variant="span" color="text-body-secondary">
                <FormattedMessage {...messages.more} values={{ count: unlisted }} />
              </Box>
            </li>
          )}
        </ul>
        {reviewed > 0 && (
          <Alert type="warning">
            <FormattedMessage {...messages.reviewedWarning} values={{ reviewed }} />
          </Alert>
        )}
        {count > 0 && remaining === 0 && (
          <Alert type="info">
            <FormattedMessage {...messages.emptiesSet} />
          </Alert>
        )}
      </SpaceBetween>
    </Modal>
  );
};

export default RemoveDocumentsModal;
