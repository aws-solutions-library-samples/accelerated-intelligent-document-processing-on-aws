// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The edit page's model for a case item: a review item about a step of a workflow case,
// not a document. It is titled with the case's title and shows the workflow's name, the
// step's title and the due time above the work area, the content parts its workflow gave
// it (ContentParts) beside the questionnaire, and is read and ended as a document's item
// is, through the same parts and operations: Claim, the answers and the edits of its
// drafts autosaved as a draft, Submit, Reject and Release. With no document of its own
// there is no editor, page grouping, report, History or Send back. Anyone who works the
// queue, an Admin too, claims an open item to answer it.
import React, { useMemo } from 'react';
import { useLocation } from 'react-router';
import { defineMessages, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';
import { Alert, Box, Container, Grid, Header, KeyValuePairs, SpaceBetween } from '@cloudscape-design/components';

import type { ReviewCase } from '../../graphql/generated/operation-types';
import { useOptionalReviewWork } from '../../hooks/use-review-work';
import useUserRole from '../../hooks/use-user-role';
import { describeApiError } from '../../hooks/utils/graphql-error';
import { useFormatters } from '../../i18n/format';
import { parseEditOrigin, productionQueuePath } from '../../routes/constants';
import { formatDateTime } from '../../utils/date-time';
import { QueueItemState, reviewItemStateView } from '../common/review-status';
import { parseResult } from '../questionnaire/questionnaire';
import { editActiveHref, editTrail } from '../review-queues/breadcrumbs';
import ContentParts, { parseContentParts } from '../review-queues/ContentParts';
import { claimItem, itemName, rejectItem, releaseItem, reviewErrorCode } from '../review-queues/review-api';
import { reviewInformationTitle } from '../review-queues/ReviewTaskContext';
import { productionWorkItemId } from '../review-queues/work-item-ids';
import type { EditAction } from './EditScreen';
import { EditPageError, editPageErrorText, editScreenSharedMessages, failedActionMessages } from './edit-messages';
import type { EditExit, EditModel, EditNavigation } from './edit-model';
import { itemFailedModel, notAMemberModel } from './edit-mode-states';
import { useProductionItemEdit } from './production-item-edit-adapter';
import { lockedReasonOf, productionItemMessages as shared } from './production-item-edit-model';
import { productionQuestionnaireView, submitActionMessage } from './production-item-questionnaire';
import useReviewAnswers from './use-review-answers';
import { useLeavePath } from './use-edit-exit';
import type { EditorSession } from './use-editor-session';

const messages = defineMessages<{
  workflowLabel: NoMessageValues;
  stepLabel: NoMessageValues;
  dueLabel: NoMessageValues;
  primaryHint: NoMessageValues;
  rejectHint: NoMessageValues;
  rejectHeader: NoMessageValues;
  rejectBody: NoMessageValues;
  rejectAction: NoMessageValues;
  submitted: { readonly name: string };
}>({
  workflowLabel: {
    id: 'editScreen.caseItem.workflow',
    defaultMessage: 'Workflow',
    description:
      "Label, in a case item's Review information panel, of the name of the workflow its case runs (its id on an item created before names were kept). A case item is a review item about a step of a workflow case, such as an insurance claim.",
  },
  stepLabel: {
    id: 'editScreen.caseItem.step',
    defaultMessage: 'Step',
    description:
      "Label, in a case item's Review information panel, of the title of the workflow step that put the item in review (its id on an item created before titles were kept).",
  },
  dueLabel: {
    id: 'editScreen.caseItem.due',
    defaultMessage: 'Due',
    description: "Label, in a case item's Review information panel, of when the item is due: a date and time, or a dash when none is set.",
  },
  primaryHint: {
    id: 'editScreen.caseItem.primaryHint',
    defaultMessage: 'Finish the review: submit your answers to the workflow.',
    description: "Hint of Submit in the action bar of a case item's page. Submit opens a dialog that asks for a reason and a note.",
  },
  rejectHint: {
    id: 'editScreen.caseItem.rejectHint',
    defaultMessage: 'End the review and reject this item. A reason is asked for first.',
    description: "Hover text of Reject in the action bar of a case item's page while it is available.",
  },
  rejectHeader: {
    id: 'editScreen.caseItem.rejectHeader',
    defaultMessage: 'Reject this item',
    description: "Title of the dialog that Reject opens on a case item's page, which asks why the item is rejected.",
  },
  rejectBody: {
    id: 'editScreen.caseItem.rejectBody',
    defaultMessage: 'The review ends and the item is rejected. The workflow gets the rejection, with the answers you gave.',
    description: "Text of the dialog that Reject opens on a case item's page: what rejecting the item does.",
  },
  rejectAction: {
    id: 'editScreen.caseItem.action.reject',
    defaultMessage: 'reject the item',
    description:
      'Infinitive verb phrase placed inside the shared error sentence ("Failed to {action}: {error}", or the permission sentence) when Reject failed on a case item\'s page.',
  },
  submitted: {
    id: 'editScreen.caseItem.submitted',
    defaultMessage: '{name} was submitted.',
    description: "Notice shown as a case item's page closes after Submit ended the review. {name} is the item's title.",
  },
});

/** What a failed action was trying to do, as the phrase the shared error sentence takes. */
const failedActionOf = (action: EditAction): TypedMessageDescriptor<NoMessageValues> => {
  if (action === 'reject') return messages.rejectAction;
  if (action === 'process' || action === 'send-back') return submitActionMessage;
  return failedActionMessages[action];
};

/** Only the holder answers (the panel is read-only to anyone else), so a save assigns nothing first. */
const heldAlready = async (): Promise<boolean> => true;

/**
 * Why the item is in review, as a document's panel gives its routing reason, and what it is
 * about. The reason is left to the content parts when they give it.
 */
const CaseContext = ({ reviewCase, showReason }: { reviewCase: ReviewCase; showReason: boolean }): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  return (
    <Container header={<Header variant="h2">{intl.formatMessage(reviewInformationTitle)}</Header>}>
      <SpaceBetween size="m">
        {showReason && reviewCase.reason && <Alert type="warning">{reviewCase.reason}</Alert>}
        <KeyValuePairs
          columns={3}
          items={[
            // An item created before the names were kept shows the ids.
            { label: intl.formatMessage(messages.workflowLabel), value: reviewCase.workflowName || reviewCase.workflowId },
            { label: intl.formatMessage(messages.stepLabel), value: reviewCase.stepTitle || reviewCase.stepId },
            { label: intl.formatMessage(messages.dueLabel), value: reviewCase.dueAt ? formatDateTime(reviewCase.dueAt, locale) : '—' },
          ]}
        />
      </SpaceBetween>
    </Container>
  );
};

export const useCaseItemEditModel = (objectKey: string, session: EditorSession): EditModel => {
  const intl = useIntl();
  const adapter = useProductionItemEdit(objectKey, undefined, { withDocument: false });
  const { detail, loadError, reload } = adapter;
  const answers = useReviewAnswers({ detail, ensureAssigned: heldAlready, reload });
  const parts = useMemo(() => parseContentParts(detail?.content), [detail?.content]);
  const reviewWork = useOptionalReviewWork();
  const leavePath = useLeavePath();
  const { isAdmin } = useUserRole();
  const location = useLocation();

  const name = itemName(detail?.item ?? { objectKey });
  const queueId = detail?.item.queue;
  // The trail the user came by; without one, an Admin works items from Review Management
  // and anyone else from Tasks.
  const origin = parseEditOrigin(location.search) ?? (isAdmin ? 'review' : 'tasks');
  const navigation: EditNavigation = {
    trail: editTrail(
      {
        origin,
        objectKey,
        name,
        queue: queueId
          ? { crumb: { text: detail?.queueName || queueId, href: `#${productionQueuePath(queueId)}` }, view: 'production' }
          : null,
      },
      intl,
    ),
    activeHref: editActiveHref(origin),
  };

  if (loadError && !detail) {
    const code = reviewErrorCode(loadError);
    const { state } =
      code === 'NOT_ASSIGNED' || code === 'NOT_A_MEMBER' ? notAMemberModel(intl) : itemFailedModel(loadError, () => void reload(), intl);
    return { navigation, state };
  }
  if (!detail) return { navigation, state: { kind: 'loading', text: intl.formatMessage(shared.loading) } };

  const { item } = detail;
  const claimed = item.state === QueueItemState.CLAIMED;
  const terminal = !claimed && item.state !== QueueItemState.OPEN;
  const canEdit = claimed && item.isMine;
  // With no document, the item shows what an item of a queue that shows no pages and no
  // extracted data shows: the questionnaire, and Submit.
  const view = productionQuestionnaireView({
    detail: { ...detail, extractedData: 'hidden', documentPages: 'not_shown' },
    answers,
    canEdit,
    busy: session.busy !== null,
    objectKey,
    intl,
  });
  const lockedReason = terminal
    ? lockedReasonOf(item.state, intl)
    : canEdit
      ? undefined
      : item.ownerEmail
        ? intl.formatMessage(editScreenSharedMessages.assignedTo, { assignee: item.ownerEmail })
        : intl.formatMessage(shared.notAssignedToYou);
  const queuePath = productionQueuePath(item.queue);
  const done = (message: string): EditExit => ({ to: leavePath(queuePath), message, workItemId: productionWorkItemId(objectKey) });
  const result = parseResult(detail.result);

  return {
    navigation,
    state: {
      kind: 'ready',
      // Titled with its case's title; its key names no document, so it is not shown.
      header: {
        title: name,
        status: reviewItemStateView(item.state, intl).label,
        objectKey,
        hideObjectKey: true,
        source: null,
        offerReport: false,
      },
      notices: [],
      context: item.case ? <CaseContext reviewCase={item.case} showReason={!parts.some((p) => p.type === 'reason')} /> : undefined,
      // The parts beside the questionnaire from the m breakpoint: the page's own aside waits
      // for l, to leave an editor its width, and a case item has no editor. Once the item is
      // submitted, its drafts show the edits the result recorded.
      aside: parts.length ? undefined : view.aside,
      content: parts.length ? (
        <Grid gridDefinition={[{ colspan: { default: 12, m: 8 } }, { colspan: { default: 12, m: 4 } }]}>
          <ContentParts
            parts={parts}
            drafts={result ? result.drafts : answers.drafts}
            onDraft={canEdit && !result ? answers.setDraft : undefined}
            disabled={session.busy !== null}
          />
          {view.aside}
        </Grid>
      ) : (
        view.content
      ),
      bar: {
        primaryLabel: view.finishLabel,
        primaryHint: intl.formatMessage(messages.primaryHint),
        primaryDisabledReason: lockedReason,
        // Anyone who works the queue, an Admin too, claims an open item to answer it.
        showClaim: item.state === QueueItemState.OPEN,
        // Release and Reject are the holder's, as Submit is.
        showSkip: canEdit,
        showReject: canEdit,
        rejectDisabledReason: detail.rejectReasons.length === 0 ? intl.formatMessage(shared.noRejectReasons) : undefined,
        rejectHint: intl.formatMessage(messages.rejectHint),
        showRefresh: true,
        offerHistory: false,
      },
      editor: null,
      board: null,
      history: { objectKey },
      release: {
        header: intl.formatMessage(shared.skipHeader),
        reasons: detail.releaseReasons,
        body: <Box>{intl.formatMessage(shared.skipBody)}</Box>,
        run: async (reason, reviewNote) => {
          // Release keeps the answers as a draft: what was typed last is saved first, or nothing is released.
          await view.keep();
          await releaseItem(item, reason, reviewNote);
          answers.settled();
          return done(intl.formatMessage(editScreenSharedMessages.returnedToQueue, { name }));
        },
      },
      reject: {
        header: intl.formatMessage(messages.rejectHeader),
        reasons: detail.rejectReasons,
        body: <Box>{intl.formatMessage(messages.rejectBody)}</Box>,
        confirmLabel: intl.formatMessage(shared.rejectConfirm),
        run: async (reason, reviewNote) => {
          // The answers given so far are recorded with the rejection; required ones are not enforced.
          await rejectItem(item, reason, reviewNote, await view.submission(), answers.currentDrafts());
          answers.settled();
          return done(intl.formatMessage(shared.rejected, { name }));
        },
      },
      process: {
        // A required question left unanswered holds Submit, naming the questions.
        precheck: view.precheck,
        // Asked first: the queue's accepted reason, if it lists any, and a review note.
        confirm: {
          kind: 'review-completion',
          subject: 'case',
          objectKey,
          cycleId: item.cycleId,
          acceptedReasons: detail.acceptedReasons,
          reroutedReasons: [],
        },
        run: async (ending) => {
          try {
            await adapter.complete(ending, await view.submission(), answers.currentDrafts());
          } catch (err) {
            throw view.refusal(err);
          }
          answers.settled();
          return done(intl.formatMessage(messages.submitted, { name }));
        },
      },
      claim: async () => {
        reviewWork?.beginMutation();
        try {
          await claimItem(item);
          await reload();
        } finally {
          void reviewWork?.refresh();
        }
        return intl.formatMessage(editScreenSharedMessages.claimed, { name });
      },
      refresh: adapter.refresh,
      cancelTo: leavePath(queuePath),
      failures: {
        surface: 'flash',
        describe: (action, err) =>
          describeApiError(err instanceof EditPageError ? editPageErrorText(err, intl) : err, failedActionOf(action), intl),
        after: () => void reload(),
      },
    },
  };
};
