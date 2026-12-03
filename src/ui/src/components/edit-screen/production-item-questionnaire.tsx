// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What a production review item's queue settings change on its edit page, for the
// Production model (production-item-edit-model.tsx):
//
// - Extracted data: Edit shows the editor as before; View only shows it read-only, with
//   no Save and no page regrouping; Hidden shows no extracted data, only the document.
// - Document pages: Not shown shows neither the document nor its data: the item shows
//   its Questionnaire and the reasons it was queued (the Review Reason above the work area).
// - The Questionnaire panel beside the content, the earlier results of the document's
//   current processing, and, once the item is submitted, its result.
// - The finishing button reads Submit when the item has a questionnaire or its extracted
//   data isn't Edit, and Process Changes otherwise. Submit is held while a required
//   question is unanswered, naming the questions; a refusal by the service
//   (ANSWERS_INVALID) names them too and marks them on the panel.
//
// The service enforces View only, Hidden and the answers' checks; this is display.
import React from 'react';
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';
import { Alert, Box, Container, Header, SpaceBetween } from '@cloudscape-design/components';

import type { ReviewItemDetail } from '../../graphql/generated/operation-types';
import { describeApiError, extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';
import FileViewer from '../document-viewer/FileViewer';
import {
  documentPagesMode,
  extractedDataMode,
  finishesWithSubmit,
  parseEarlierResults,
  parseResult,
  refusedAnswers,
  type DocumentPagesMode,
  type ExtractedDataMode,
} from '../questionnaire/questionnaire';
import QuestionnairePanel from '../questionnaire/QuestionnairePanel';
import { EarlierResults, SubmittedResult } from '../questionnaire/ReviewResults';
import { reviewErrorCode } from '../review-queues/review-api';
import { EditPageError } from './edit-messages';
import type { ReviewAnswers } from './use-review-answers';

const messages = defineMessages<{
  submit: NoMessageValues;
  submitHint: NoMessageValues;
  submitAction: NoMessageValues;
  answerFirst: { readonly questions: string };
  answersRefused: { readonly questions: string };
  saveAnswersAction: NoMessageValues;
  staleAnswers: NoMessageValues;
  viewOnlyQueue: NoMessageValues;
  documentHeader: NoMessageValues;
  fixAnswers: { readonly questions: string };
  answersNotSaved: NoMessageValues;
  nothingShown: NoMessageValues;
}>({
  submit: {
    id: 'editScreen.productionItem.submit',
    defaultMessage: 'Submit',
    description:
      "The finishing button of a review item's edit page when the item has a questionnaire or its extracted data can't be edited (it reads Process Changes otherwise). It asks how the review ends.",
  },
  submitHint: {
    id: 'editScreen.productionItem.submitHint',
    defaultMessage: 'Finish the review: submit it with your answers, or send the document back to be processed again.',
    description: "Hint of Submit in the action bar of a review item's edit page. Submit opens a dialog that offers those two endings.",
  },
  submitAction: {
    id: 'editScreen.productionItem.action.submit',
    defaultMessage: 'submit the review',
    description:
      'Infinitive verb phrase placed inside the shared error sentence ("Failed to {action}: {error}", or the permission sentence) when Submit failed on a review item\'s edit page.',
  },
  answerFirst: {
    id: 'editScreen.productionItem.answerFirst',
    defaultMessage: 'Answer the required questions before submitting: {questions}',
    description: "Error on a review item's edit page when Submit is pressed with required questions unanswered. {questions} lists them.",
  },
  answersRefused: {
    id: 'editScreen.productionItem.answersRefused',
    defaultMessage: 'These answers were not accepted: {questions}',
    description:
      "Why Submit failed on a review item's edit page: the server refused answers. {questions} lists each question with the server's reason, in English.",
  },
  saveAnswersAction: {
    id: 'editScreen.productionItem.action.saveAnswers',
    defaultMessage: 'save your answers',
    description:
      'Infinitive verb phrase placed inside the shared error sentence ("Failed to {action}: {error}", or the permission sentence) when the questionnaire answers of a review item could not be saved.',
  },
  staleAnswers: {
    id: 'editScreen.productionItem.staleAnswers',
    defaultMessage:
      'Newer answers to this questionnaire were saved, perhaps in another tab, so they have been reloaded. Check them before you submit.',
    description: "Notice in a review item's Questionnaire panel when saving found newer answers, which the page then reloaded.",
  },
  viewOnlyQueue: {
    id: 'editScreen.productionItem.viewOnlyQueue',
    defaultMessage:
      "The extracted data can't be changed in this queue. If a value is wrong, release the item or reject the document, and give the reason.",
    description: "Notice at the top of a review item's edit page when the item's queue shows its extracted data View only.",
  },
  documentHeader: {
    id: 'editScreen.productionItem.documentHeader',
    defaultMessage: 'Document',
    description: "Heading of the document viewer of a review item's edit page when the queue hides the extracted data.",
  },
  fixAnswers: {
    id: 'editScreen.productionItem.fixAnswers',
    defaultMessage: 'Correct these answers before submitting: {questions}',
    description:
      "Error on a review item's edit page when Submit is pressed with answers that are not valid (too long, out of range). {questions} lists the questions.",
  },
  answersNotSaved: {
    id: 'editScreen.productionItem.answersNotSaved',
    defaultMessage: 'Your latest answers could not be saved',
    description:
      "Why Release failed on a review item's edit page, shown as the error inside the shared error sentence: the answers could not be saved first, so the item was not given back.",
  },
  nothingShown: {
    id: 'editScreen.productionItem.nothingShown',
    defaultMessage: 'This queue shows no document pages, and this item has no questions to answer. The reasons it was queued are above.',
    description:
      "Shown in the work area of a review item's edit page when its queue shows no document pages and the item has no questionnaire or results.",
  },
});

export interface ProductionQuestionnaireView {
  extractedData: ExtractedDataMode;
  documentPages: DocumentPagesMode;
  /** The editor is shown: extracted data not Hidden and pages shown. */
  showEditor: boolean;
  /** The finishing button reads Submit. */
  submit: boolean;
  /** The finishing button's label when it reads Submit; undefined: Process Changes. */
  finishLabel: string | undefined;
  finishHint: string | undefined;
  /** Why the editor is read-only for this queue (View only), for a person who may otherwise edit. */
  viewOnlyReason: string | undefined;
  /** Beside the content: earlier results, the submitted result and the Questionnaire panel. */
  aside: React.ReactNode;
  /** In the editor's place when it is not shown. */
  content: React.ReactNode;
  /** Before Submit: the required questions unanswered, worded; null when it may go ahead. */
  precheck: () => string | null;
  /**
   * The answers to submit, or undefined when the item asks nothing. Waits for a save in
   * flight, and throws when that found newer answers: the person has not seen them.
   */
  submission: () => Promise<Record<string, unknown> | undefined>;
  /** Before Release: the answers are saved, or it throws and the item is not given back. */
  keep: () => Promise<void>;
  /** A refusal of the answers, worded and marked on the panel; any other error as it is. */
  refusal: (err: unknown) => unknown;
}

interface ViewArgs {
  detail: ReviewItemDetail;
  answers: ReviewAnswers;
  /** The person may answer now. */
  canEdit: boolean;
  /** An action is running: the answers can't change meanwhile. */
  busy: boolean;
  objectKey: string;
  intl: IntlShape;
}

export const productionQuestionnaireView = ({ detail, answers, canEdit, busy, objectKey, intl }: ViewArgs): ProductionQuestionnaireView => {
  const extractedData = extractedDataMode(detail.extractedData);
  const documentPages = documentPagesMode(detail.documentPages);
  const { questionnaire } = answers;
  const result = parseResult(detail.result);
  const earlier = parseEarlierResults(detail.earlierResults);
  const submit = finishesWithSubmit(questionnaire, extractedData);
  // Answering ends with the review: a submitted item shows what it recorded.
  const answering = canEdit && !result;
  const labelOf = (key: string) => questionnaire?.questions.find((q) => q.key === key)?.label ?? key;

  const panel = questionnaire && (
    <QuestionnairePanel
      questionnaire={questionnaire}
      answers={result ? result.answers : answers.answers}
      onAnswer={answering ? answers.setAnswer : undefined}
      disabled={busy}
      showErrors={answers.showErrors}
      refused={answers.refused}
      saveState={answers.saveState}
      saveError={answers.saveError ? describeApiError(answers.saveError, messages.saveAnswersAction, intl) : null}
      notice={
        answers.stale && (
          <Alert type="info" dismissible onDismiss={answers.clearStale}>
            {intl.formatMessage(messages.staleAnswers)}
          </Alert>
        )
      }
    />
  );
  const parts = [
    earlier.length > 0 && <EarlierResults key="earlier" entries={earlier} />,
    result && <SubmittedResult key="result" result={result} />,
  ];
  const aside =
    panel || parts.some(Boolean) ? (
      <SpaceBetween size="l">
        {parts}
        {panel}
      </SpaceBetween>
    ) : null;

  const showEditor = documentPages === 'shown' && extractedData !== 'hidden';
  const content =
    documentPages === 'shown' && extractedData === 'hidden' ? (
      <Container header={<Header variant="h2">{intl.formatMessage(messages.documentHeader)}</Header>}>
        <FileViewer objectKey={objectKey} />
      </Container>
    ) : documentPages === 'not_shown' && !aside ? (
      <Container>
        <Box color="text-body-secondary">{intl.formatMessage(messages.nothingShown)}</Box>
      </Container>
    ) : null;

  return {
    extractedData,
    documentPages,
    showEditor,
    submit,
    finishLabel: submit ? intl.formatMessage(messages.submit) : undefined,
    finishHint: submit ? intl.formatMessage(messages.submitHint) : undefined,
    viewOnlyReason: canEdit && extractedData === 'view_only' ? intl.formatMessage(messages.viewOnlyQueue) : undefined,
    aside,
    content,
    precheck: () => {
      if (!questionnaire || !answering) return null;
      const { missing, invalid } = answers.check();
      const said = [
        missing.length && intl.formatMessage(messages.answerFirst, { questions: intl.formatList(missing.map((q) => q.label)) }),
        invalid.length && intl.formatMessage(messages.fixAnswers, { questions: intl.formatList(invalid.map((q) => q.label)) }),
      ].filter((x): x is string => !!x);
      return said.length ? said.join(' ') : null;
    },
    submission: async () => {
      if (!questionnaire) return undefined;
      if ((await answers.flush()) === 'stale') throw new EditPageError({ descriptor: messages.staleAnswers });
      return answers.current();
    },
    keep: async () => {
      if (!questionnaire) return;
      const outcome = await answers.flush();
      if (outcome === 'stale') throw new EditPageError({ descriptor: messages.staleAnswers });
      if (outcome === 'failed') throw new EditPageError({ descriptor: messages.answersNotSaved });
    },
    refusal: (err) => {
      if (reviewErrorCode(err) !== 'ANSWERS_INVALID') return err;
      const named = refusedAnswers(extractGraphQLErrorMessage(err));
      answers.setRefused(Object.fromEntries(named.map(({ key, reason }) => [key, reason])));
      const questions = named.map(({ key, reason }) => `${labelOf(key)} (${reason})`).join(', ');
      return new EditPageError({ descriptor: messages.answersRefused, values: { questions } });
    },
  };
};

/** The phrase a failed Submit's error sentence takes. */
export const submitActionMessage = messages.submitAction;
