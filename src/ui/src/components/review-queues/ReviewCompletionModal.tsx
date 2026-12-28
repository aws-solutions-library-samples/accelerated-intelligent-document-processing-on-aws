// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// How a review ends, asked when the reviewer chooses Process Changes on a Production
// item: complete it (the corrections are kept and processing continues), reroute it
// (complete it with a reroute reason: routing rules then decide where it goes), or send
// the document back to be processed again (the corrections and any page regrouping are
// discarded, and the dialog says so). Complete and reroute take a reason from the
// queue's list (required when that list has entries; reroute is offered only when the
// queue has reroute reasons), and every ending takes an optional review note, kept with
// the review result.
//
// The reviewer chooses the ending and nothing else: where the run starts is the
// server's decision. For the ending chosen, the dialog shows what the server answers
// (getReviewCompletionPlan, read once for both endings while the dialog is open): the
// step the run starts at, each step with whether it runs, and the sections extracted
// again. When that cannot be read the dialog says so and offers Retry, and the review
// can still be finished. A case item's ending runs nothing here (its answers go back to
// the workflow), so the dialog reads no plan for one.
import React, { useCallback, useEffect, useState } from 'react';
import type { SelectProps } from '@cloudscape-design/components';
import { Alert, Box, Button, FormField, Modal, RadioGroup, Select, SpaceBetween, Textarea } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import type { ReviewCompletionPlan } from '../../graphql/generated/operation-types';
import { MAX_NOTE_LENGTH } from '../common/ReasonModal';
import type { ReviewEnding, ReviewReasonChoice } from '../edit-screen/edit-model';
import PlannedSteps from '../run-plan/PlannedSteps';
import { getReviewCompletionPlan } from '../run-plan/run-plan-api';
import usePlannedRun from '../run-plan/use-planned-run';

export type ReviewOutcome = 'complete' | 'reroute' | 'send-back';

const messages = defineMessages<{
  header: NoMessageValues;
  outcomeLabel: NoMessageValues;
  complete: NoMessageValues;
  completeDescription: NoMessageValues;
  completeCaseDescription: NoMessageValues;
  reroute: NoMessageValues;
  rerouteDescription: NoMessageValues;
  sendBack: NoMessageValues;
  sendBackDescription: NoMessageValues;
  reviewReason: NoMessageValues;
  rerouteReason: NoMessageValues;
  reasonRequired: NoMessageValues;
  reasonPlaceholder: NoMessageValues;
  rerouteTarget: { readonly target: string };
  noReasons: NoMessageValues;
  discardWarning: NoMessageValues;
  noteLabel: NoMessageValues;
  noteDescription: NoMessageValues;
  noteTooLong: { readonly max: number };
  errorHeader: NoMessageValues;
  cancel: NoMessageValues;
  confirmComplete: NoMessageValues;
  confirmSendBack: NoMessageValues;
  confirmReroute: NoMessageValues;
}>({
  header: {
    id: 'reviewQueues.completionModal.header',
    defaultMessage: 'Finish the review',
    description: 'Header of the dialog that asks how a review ends, opened by Process Changes on a review item.',
  },
  outcomeLabel: {
    id: 'reviewQueues.completionModal.outcomeLabel',
    defaultMessage: 'How does this review end?',
    description: 'Label of the choice between completing a review and sending the document back.',
  },
  complete: {
    id: 'reviewQueues.completionModal.complete',
    defaultMessage: 'Complete the review',
    description: 'Review outcome option: the review is finished with the corrections made.',
  },
  completeDescription: {
    id: 'reviewQueues.completionModal.completeDescription',
    defaultMessage: 'Your corrections are kept and processing continues with them.',
    description: 'Help under the Complete the review option.',
  },
  completeCaseDescription: {
    id: 'reviewQueues.completionModal.completeCaseDescription',
    defaultMessage: 'Your answers go back to the workflow, which continues with them.',
    description:
      'Help under the Complete the review option for a case item, a review item about a step of a workflow case: completing it returns the answers to the workflow.',
  },
  reroute: {
    id: 'reviewQueues.completionModal.reroute',
    defaultMessage: 'Reroute the document',
    description:
      'Review outcome option: the review is completed with a reroute reason, so routing rules can send the document to another queue or team.',
  },
  rerouteDescription: {
    id: 'reviewQueues.completionModal.rerouteDescription',
    defaultMessage: 'Your corrections are kept. Routing rules decide where the document goes for the reason you choose.',
    description: 'Help under the Reroute the document option.',
  },
  reviewReason: {
    id: 'reviewQueues.completionModal.reviewReason',
    defaultMessage: 'Review reason',
    description:
      "Label, and screen-reader name, of the list of the queue's reasons for completing a review, in the dialog that asks how a review ends.",
  },
  rerouteReason: {
    id: 'reviewQueues.completionModal.rerouteReason',
    defaultMessage: 'Reroute reason',
    description:
      "Label, and screen-reader name, of the list of the queue's reroute reasons, in the dialog that asks how a review ends. Each reason names where the document goes.",
  },
  reasonRequired: {
    id: 'reviewQueues.completionModal.reasonRequired',
    defaultMessage: 'Choose a reason.',
    description: 'Error under the reason list of the review completion dialog when the review is finished without a reason.',
  },
  reasonPlaceholder: {
    id: 'reviewQueues.completionModal.reasonPlaceholder',
    defaultMessage: 'Choose a reason',
    description: 'Placeholder of the reason list of the review completion dialog until a reason is chosen.',
  },
  rerouteTarget: {
    id: 'reviewQueues.completionModal.rerouteTarget',
    defaultMessage: 'Goes to: {target}',
    description:
      'Shown under a reroute reason in the review completion dialog. {target} is where the reason sends the document: a review queue or a named team, as the Admin wrote it.',
  },
  noReasons: {
    id: 'reviewQueues.completionModal.noReasons',
    defaultMessage: 'This queue lists no reasons for completing a review, so none is asked.',
    description: 'Shown in the review completion dialog, when Complete the review is chosen and the queue has no accepted reasons.',
  },
  sendBack: {
    id: 'reviewQueues.completionModal.sendBack',
    defaultMessage: 'Send back for reprocessing',
    description: 'Review outcome option: the document is processed again, without this review. The system decides where the run starts.',
  },
  sendBackDescription: {
    id: 'reviewQueues.completionModal.sendBackDescription',
    defaultMessage: 'The document is processed again without this review. It can return to a review queue afterwards.',
    description: 'Help under the Send back for reprocessing option.',
  },
  discardWarning: {
    id: 'reviewQueues.completionModal.discardWarning',
    defaultMessage:
      'The corrections and any page regrouping are discarded, and the document is processed again from classification (from the beginning in Blueprint mode).',
    description:
      'Warning shown when Send back for reprocessing is chosen. Classification is a processing step; Blueprint mode is the processing mode that uses an AWS managed blueprint service (Amazon Bedrock Data Automation or Amazon Textract Insights).',
  },
  noteLabel: {
    id: 'reviewQueues.completionModal.noteLabel',
    defaultMessage: 'Review note (optional)',
    description: 'Label of the free-text review note of the review completion dialog, for every ending (complete, reroute, send back).',
  },
  noteDescription: {
    id: 'reviewQueues.completionModal.noteDescription',
    defaultMessage: 'Kept with the review result; later reviewers and downstream systems can read it.',
    description: 'Help under the label of the review note of the review completion dialog.',
  },
  noteTooLong: {
    id: 'reviewQueues.completionModal.noteTooLong',
    defaultMessage: 'Keep the note to {max, number} characters.',
    description:
      'Error under the review note of the review completion dialog when it is too long. {max} is the largest number of characters.',
  },
  errorHeader: {
    id: 'reviewQueues.completionModal.errorHeader',
    defaultMessage: 'The document was not sent back',
    description: 'Heading of the error in the review completion dialog when a send-back failed or was refused.',
  },
  cancel: {
    id: 'reviewQueues.completionModal.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the review completion dialog.',
  },
  confirmComplete: {
    id: 'reviewQueues.completionModal.confirmComplete',
    defaultMessage: 'Complete review',
    description: 'Primary button of the review completion dialog when Complete the review is chosen.',
  },
  confirmSendBack: {
    id: 'reviewQueues.completionModal.confirmSendBack',
    defaultMessage: 'Send back',
    description: 'Primary button of the review completion dialog when Send back for reprocessing is chosen.',
  },
  confirmReroute: {
    id: 'reviewQueues.completionModal.confirmReroute',
    defaultMessage: 'Reroute',
    description: 'Primary button of the review completion dialog when Reroute the document is chosen.',
  },
});

interface ReviewCompletionModalProps {
  visible: boolean;
  /** The review item the dialog finishes: its document, and the review cycle it is in. */
  objectKey: string;
  cycleId: string;
  /** What the item is about: a document (the default), or a workflow case's step, whose ending runs nothing here. */
  subject?: 'document' | 'case';
  /** Offer Send back for reprocessing. Without it the dialog confirms completion only. */
  canSendBack: boolean;
  /** The queue's accepted reasons; with none, Complete asks no reason. */
  acceptedReasons?: readonly ReviewReasonChoice[];
  /** The queue's reroute reasons; with none, Reroute is not offered. */
  reroutedReasons?: readonly ReviewReasonChoice[];
  /** The outcome being carried out; the dialog cannot be changed or dismissed meanwhile. */
  busy: ReviewOutcome | null;
  /** Why the last send-back did not go through, in words. */
  error?: string | null;
  /** Complete or reroute, with the reason chosen and the review note. */
  onComplete: (ending: ReviewEnding) => void;
  onSendBack: (reviewNote: string | undefined) => void;
  onCancel: () => void;
}

const ReviewCompletionModal = ({
  visible,
  objectKey,
  cycleId,
  subject = 'document',
  canSendBack,
  acceptedReasons = [],
  reroutedReasons = [],
  busy,
  error = null,
  onComplete,
  onSendBack,
  onCancel,
}: ReviewCompletionModalProps): React.JSX.Element => {
  const intl = useIntl();
  const [outcome, setOutcome] = useState<ReviewOutcome>('complete');
  const [note, setNote] = useState('');
  // The chosen reason's key, for Complete or Reroute; reset when the ending changes.
  const [reason, setReason] = useState<string | null>(null);
  const [submitted, setSubmitted] = useState(false);
  // What each ending runs: one read for both, made while the dialog is open.
  const loadPlan = useCallback(() => getReviewCompletionPlan(objectKey, cycleId), [objectKey, cycleId]);
  const caseItem = subject === 'case';
  const planned = usePlannedRun<ReviewCompletionPlan>(loadPlan, visible && !caseItem);

  // Each opening starts from the same choice: a dialog reopened after Cancel must not
  // come back set to send the document back.
  useEffect(() => {
    if (!visible) return;
    setOutcome('complete');
    setNote('');
    setReason(null);
    setSubmitted(false);
  }, [visible]);

  const working = busy !== null;
  const sendingBack = outcome === 'send-back';
  const rerouting = outcome === 'reroute';
  const noteTooLong = note.length > MAX_NOTE_LENGTH;
  // A reroute completes the review, so it runs what Complete runs.
  const plan = planned.plan && (sendingBack ? planned.plan.sendBack : planned.plan.complete);
  const reasons = rerouting ? reroutedReasons : sendingBack ? [] : acceptedReasons;
  const options: SelectProps.Option[] = reasons.map((r) => ({
    value: r.key,
    label: r.label,
    description: r.target ? intl.formatMessage(messages.rerouteTarget, { target: r.target }) : undefined,
  }));
  const selectedOption = options.find((o) => o.value === reason) ?? null;
  const reasonMissing = options.length > 0 && !selectedOption;

  const chooseOutcome = (next: ReviewOutcome): void => {
    setOutcome(next);
    setReason(null);
    setSubmitted(false);
  };

  // The button is disabled while the note is too long, so every ending has a note that fits.
  const confirm = (): void => {
    const reviewNote = note.trim() || undefined;
    if (sendingBack) {
      onSendBack(reviewNote);
      return;
    }
    setSubmitted(true);
    if (reasonMissing) return;
    onComplete({ result: rerouting ? 'rerouted' : 'accepted', reason: selectedOption?.value, reviewNote });
  };

  return (
    <Modal
      visible={visible}
      onDismiss={working ? () => undefined : onCancel}
      header={intl.formatMessage(messages.header)}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" disabled={working} onClick={onCancel}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            <Button variant="primary" loading={working} disabled={noteTooLong} onClick={confirm}>
              {intl.formatMessage(sendingBack ? messages.confirmSendBack : rerouting ? messages.confirmReroute : messages.confirmComplete)}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {error && (
          <Alert type="error" header={intl.formatMessage(messages.errorHeader)}>
            {error}
          </Alert>
        )}
        <FormField label={intl.formatMessage(messages.outcomeLabel)}>
          <RadioGroup
            value={outcome}
            onChange={({ detail }) => chooseOutcome(detail.value as ReviewOutcome)}
            items={[
              {
                value: 'complete',
                label: intl.formatMessage(messages.complete),
                description: intl.formatMessage(caseItem ? messages.completeCaseDescription : messages.completeDescription),
                disabled: working,
              },
              ...(reroutedReasons.length > 0
                ? [
                    {
                      value: 'reroute',
                      label: intl.formatMessage(messages.reroute),
                      description: intl.formatMessage(messages.rerouteDescription),
                      disabled: working,
                    },
                  ]
                : []),
              ...(canSendBack
                ? [
                    {
                      value: 'send-back',
                      label: intl.formatMessage(messages.sendBack),
                      description: intl.formatMessage(messages.sendBackDescription),
                      disabled: working,
                    },
                  ]
                : []),
            ]}
          />
        </FormField>
        {sendingBack && <Alert type="warning">{intl.formatMessage(messages.discardWarning)}</Alert>}
        {/* Completing does not wait for this: a failed read shows as a warning with Retry. */}
        <PlannedSteps plan={plan} loading={planned.loading} error={planned.error} onRetry={planned.retry} />
        {outcome === 'complete' && options.length === 0 && <Box color="text-body-secondary">{intl.formatMessage(messages.noReasons)}</Box>}
        {options.length > 0 && (
          <FormField
            label={intl.formatMessage(rerouting ? messages.rerouteReason : messages.reviewReason)}
            errorText={submitted && reasonMissing ? intl.formatMessage(messages.reasonRequired) : undefined}
          >
            <Select
              selectedOption={selectedOption}
              onChange={({ detail }) => setReason(detail.selectedOption.value ?? null)}
              options={options}
              disabled={working}
              placeholder={intl.formatMessage(messages.reasonPlaceholder)}
              ariaLabel={intl.formatMessage(rerouting ? messages.rerouteReason : messages.reviewReason)}
            />
          </FormField>
        )}
        <FormField
          label={intl.formatMessage(messages.noteLabel)}
          description={intl.formatMessage(messages.noteDescription)}
          constraintText={`${note.length}/${MAX_NOTE_LENGTH}`}
          errorText={noteTooLong ? intl.formatMessage(messages.noteTooLong, { max: MAX_NOTE_LENGTH }) : undefined}
          stretch
        >
          <Textarea value={note} rows={3} disabled={working} onChange={({ detail }) => setNote(detail.value)} />
        </FormField>
      </SpaceBetween>
    </Modal>
  );
};

export default ReviewCompletionModal;
