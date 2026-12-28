// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Ask why before a review action that is recorded in review history: a reason from a
// list and an optional note. The reason is required when the list has entries and is
// not asked when it is empty. Used by Release, Reject and Skip review on a review-queue
// item, by Skip All Reviews and Send to review on a document, and by the review
// completion dialog.
import React, { useEffect, useState } from 'react';
import type { ModalProps, SelectProps } from '@cloudscape-design/components';
import { Box, Button, FormField, Modal, Select, SpaceBetween, Textarea } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';

import { fixedReasonLabel } from './review-status';

/** The review queues' note limit; the server refuses a longer note. */
export const MAX_NOTE_LENGTH = 1000;

const messages = defineMessages<{
  cancel: NoMessageValues;
  reason: NoMessageValues;
  reasonRequired: NoMessageValues;
  reasonPlaceholder: NoMessageValues;
  note: NoMessageValues;
  reviewNote: NoMessageValues;
  noteDescription: NoMessageValues;
  reviewNoteDescription: NoMessageValues;
  noReasons: NoMessageValues;
  noteTooLong: { readonly max: number };
}>({
  cancel: {
    id: 'common.reasonModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the dialog that asks why before a review action (such as Skip All Reviews): closes it and does nothing.',
  },
  reason: {
    id: 'common.reasonModal.reason',
    defaultMessage: 'Reason',
    description: 'Label, and screen-reader name, of the list of reasons in the dialog that asks why before a review action.',
  },
  reasonRequired: {
    id: 'common.reasonModal.reasonRequired',
    defaultMessage: 'Choose a reason.',
    description: 'Error under the Reason list when the review action was confirmed without a reason.',
  },
  reasonPlaceholder: {
    id: 'common.reasonModal.reasonPlaceholder',
    defaultMessage: 'Choose a reason',
    description: 'Placeholder of the Reason list until a reason is chosen.',
  },
  note: {
    id: 'common.reasonModal.note',
    defaultMessage: 'Note',
    description: 'Label, and screen-reader name, of the free-text note in the dialog that asks why before a review action.',
  },
  reviewNote: {
    id: 'common.reasonModal.reviewNote',
    defaultMessage: 'Review note',
    description:
      'Label, and screen-reader name, of the free-text review note in the dialogs that end a review (Release, Reject, Complete, Send back, Skip review). The note is kept with the review result and shown to later reviewers and downstream systems.',
  },
  noteDescription: {
    id: 'common.reasonModal.noteDescription',
    defaultMessage: 'Optional. Kept with the reason in the review history.',
    description: 'Help text of the Note field: a note is optional and is recorded with the reason in the review history.',
  },
  reviewNoteDescription: {
    id: 'common.reasonModal.reviewNoteDescription',
    defaultMessage: 'Optional. Kept with the review result; later reviewers and downstream systems can read it.',
    description:
      'Help text of the Review note field: the note is optional, is kept with the review result, and later reviewers and downstream systems can read it.',
  },
  noReasons: {
    id: 'common.reasonModal.noReasons',
    defaultMessage: 'This queue lists no reasons for this action, so none is asked.',
    description: 'Shown in place of the Reason list when the queue has no reasons for the action: no reason is required.',
  },
  noteTooLong: {
    id: 'common.reasonModal.noteTooLong',
    defaultMessage: 'Keep the note to {max} characters.',
    description: 'Error under the Note field when the note is too long. {max} is the most characters a note may have.',
  },
});

/** A reason with a stable key (the value sent) and a label; `description` is shown under it (a reroute's target). */
export interface ReasonOption {
  value: string;
  label: string;
  description?: string;
}

interface ReasonModalProps {
  visible: boolean;
  header: string;
  /** What the action does, shown above the reason. */
  children?: React.ReactNode;
  /**
   * The reasons to choose from: fixed reason texts (worded for the reader) or keyed
   * entries. With none, no reason is asked and confirm sends `undefined`.
   */
  reasons: ReadonlyArray<string | ReasonOption>;
  /** `reviewNote` for an action that ends a review: the field reads "Review note". */
  noteLabel?: 'note' | 'reviewNote';
  confirmLabel: string;
  loading?: boolean;
  /** Confirm is disabled, showing this reason (e.g. while counting, or nothing to do). */
  confirmDisabledReason?: string | null;
  /** While true the dialog cannot be dismissed (a request is running). */
  dismissDisabled?: boolean;
  size?: ModalProps.Size;
  /** Extra controls between the summary and the reason (e.g. a checkbox). */
  extra?: React.ReactNode;
  onDismiss: () => void;
  onConfirm: (reason: string | undefined, note: string | undefined) => void;
}

const ReasonModal = ({
  visible,
  header,
  children,
  reasons,
  confirmLabel,
  loading = false,
  confirmDisabledReason = null,
  dismissDisabled = false,
  size,
  extra,
  noteLabel = 'note',
  onDismiss,
  onConfirm,
}: ReasonModalProps): React.JSX.Element => {
  const intl = useIntl();
  // The chosen reason's value; its option is built at render, so a language switch relabels it.
  const [reason, setReason] = useState<string | null>(null);
  const [note, setNote] = useState('');
  const [submitted, setSubmitted] = useState(false);

  useEffect(() => {
    if (visible) {
      setReason(null);
      setNote('');
      setSubmitted(false);
    }
  }, [visible]);

  // A fixed reason reads in the UI's language; the value sent stays the reason as given.
  // A keyed entry shows the label its queue gave it.
  const options: SelectProps.Option[] = reasons.map((r) =>
    typeof r === 'string' ? { label: fixedReasonLabel(r, intl), value: r } : { label: r.label, value: r.value, description: r.description },
  );
  const reasonAsked = options.length > 0;
  const selectedOption = options.find((o) => o.value === reason) ?? null;
  const tooLong = note.length > MAX_NOTE_LENGTH;
  const noteMessage = noteLabel === 'reviewNote' ? messages.reviewNote : messages.note;
  const noteHelp = noteLabel === 'reviewNote' ? messages.reviewNoteDescription : messages.noteDescription;

  const submit = () => {
    if (confirmDisabledReason) return;
    setSubmitted(true);
    if ((reasonAsked && !reason) || tooLong) return;
    onConfirm(reasonAsked ? (reason ?? undefined) : undefined, note.trim() || undefined);
  };

  return (
    <Modal
      visible={visible}
      onDismiss={dismissDisabled ? () => undefined : onDismiss}
      header={header}
      size={size}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss} disabled={dismissDisabled}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button
              variant="primary"
              loading={loading}
              onClick={submit}
              disabled={!!confirmDisabledReason}
              disabledReason={confirmDisabledReason ?? undefined}
            >
              {confirmLabel}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {children}
        {extra}
        {reasonAsked ? (
          <FormField
            label={intl.formatMessage(messages.reason)}
            errorText={submitted && !reason ? intl.formatMessage(messages.reasonRequired) : undefined}
          >
            <Select
              selectedOption={selectedOption}
              onChange={({ detail }) => setReason(detail.selectedOption.value ?? null)}
              options={options}
              placeholder={intl.formatMessage(messages.reasonPlaceholder)}
              ariaLabel={intl.formatMessage(messages.reason)}
            />
          </FormField>
        ) : (
          <Box color="text-body-secondary">{intl.formatMessage(messages.noReasons)}</Box>
        )}
        <FormField
          label={intl.formatMessage(noteMessage)}
          description={intl.formatMessage(noteHelp)}
          constraintText={`${note.length}/${MAX_NOTE_LENGTH}`}
          errorText={tooLong ? intl.formatMessage(messages.noteTooLong, { max: MAX_NOTE_LENGTH }) : undefined}
        >
          <Textarea value={note} onChange={({ detail }) => setNote(detail.value)} rows={3} ariaLabel={intl.formatMessage(noteMessage)} />
        </FormField>
      </SpaceBetween>
    </Modal>
  );
};

export default ReasonModal;
