// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Modal shell for synthetic generation, serving the Schema Builder deep-link
 * (`?generate=1&version=…&className=…`) that lands directly on the form with a
 * preselected configuration profile and class. The create-test-set wizard is the normal
 * entry point; both render the same fields via useGenerateSyntheticForm.
 */

import React from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import { Box, Button, Modal, SpaceBetween } from '@cloudscape-design/components';
import useGenerateSyntheticForm from './useGenerateSyntheticForm';

const messages = defineMessages<{
  header: NoMessageValues;
  cancel: NoMessageValues;
  generate: NoMessageValues;
  intro: NoMessageValues;
}>({
  header: {
    id: 'testStudio.generateSyntheticDataModal.header',
    defaultMessage: 'Generate synthetic documents',
    description:
      'Heading of the dialog that generates synthetic documents, opened from the Schema Builder or from a test set page when the Test Set Generator extension is installed.',
  },
  cancel: {
    id: 'testStudio.generateSyntheticDataModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Generate synthetic documents dialog that closes it without starting anything.',
  },
  generate: {
    id: 'testStudio.generateSyntheticDataModal.generate',
    defaultMessage: 'Generate',
    description: 'Button of the Generate synthetic documents dialog that starts the generation job. Short.',
  },
  intro: {
    id: 'testStudio.generateSyntheticDataModal.intro',
    defaultMessage:
      'Generate labeled synthetic documents (PDF + ground-truth JSON) with the Test Set Generator. This starts a background job; the resulting test set appears here when it completes.',
    description:
      'Introduction at the top of the Generate synthetic documents dialog. Test Set Generator is the name of the extension; keep PDF and JSON as they are.',
  },
});

interface GenerateSyntheticDataModalProps {
  visible: boolean;
  onDismiss: () => void;
  /** The testSetId is the resolved destination, for keying an optimistic row. */
  onStarted: (jobId: string, label: string, testSetId: string) => void;
  initialTab?: 'prompt' | 'config';
  initialVersion?: string;
  initialClassName?: string;
  /** Open on "Add to existing test set" with this set chosen. */
  initialDestination?: { testSetId: string; label: string };
}

const GenerateSyntheticDataModal = ({
  visible,
  onDismiss,
  onStarted,
  initialTab,
  initialVersion,
  initialClassName,
  initialDestination,
}: GenerateSyntheticDataModalProps): React.JSX.Element => {
  const intl = useIntl();
  const form = useGenerateSyntheticForm({
    active: visible,
    initialMode: initialTab,
    initialVersion,
    initialClassName,
    initialDestination,
  });

  const handleDismiss = () => {
    if (form.submitting) return;
    form.reset();
    onDismiss();
  };

  const handleGenerate = async () => {
    const started = await form.submit();
    if (started) onStarted(started.jobId, started.label, started.testSetId);
  };

  return (
    <Modal
      visible={visible}
      onDismiss={handleDismiss}
      header={intl.formatMessage(messages.header)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={handleDismiss} disabled={form.submitting}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button variant="primary" loading={form.submitting} disabled={!form.canSubmit} onClick={handleGenerate}>
              <FormattedMessage {...messages.generate} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        <Box variant="p" color="text-body-secondary">
          <FormattedMessage {...messages.intro} />
        </Box>
        {form.fields}
      </SpaceBetween>
    </Modal>
  );
};

export default GenerateSyntheticDataModal;
