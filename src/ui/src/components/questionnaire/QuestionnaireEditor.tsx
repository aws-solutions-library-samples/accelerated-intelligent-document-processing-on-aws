// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The Questionnaire tab of a production queue's settings: what the queue's items show
// (Extracted data: Edit, View only or Hidden; Document pages: Shown or Not shown) and the
// questions the person working an item answers, in order. Questions are added and edited
// one at a time in QuestionForm, moved up and down, and removed; nothing is saved until
// the dialog's Save, which saves a changed questionnaire as the next version. A queue
// that has a checklist and no questionnaire shows its checklist items here as the
// yes/no questions the first save makes of them.
import React, { useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { Alert, Box, Button, FormField, Header, SpaceBetween, StatusIndicator, Table, Tiles } from '@cloudscape-design/components';

import { MAX_QUESTIONS, type DocumentPagesMode, type ExtractedDataMode } from './questionnaire';
import { blankQuestion, draftProblems, moved, type DraftQuestion } from './questionnaire-draft';
import { yesNoMessages } from './answer-messages';
import QuestionForm, { operatorMessages, problemMessages, questionTypeMessages } from './QuestionForm';

type Max = { readonly max: number };

const messages = defineMessages<{
  extractedLabel: NoMessageValues;
  extractedDescription: NoMessageValues;
  edit: NoMessageValues;
  editDescription: NoMessageValues;
  viewOnly: NoMessageValues;
  viewOnlyDescription: NoMessageValues;
  hidden: NoMessageValues;
  hiddenDescription: NoMessageValues;
  pagesLabel: NoMessageValues;
  pagesDescription: NoMessageValues;
  shown: NoMessageValues;
  shownDescription: NoMessageValues;
  notShown: NoMessageValues;
  notShownDescription: NoMessageValues;
  displayNote: NoMessageValues;
  questionsHeader: NoMessageValues;
  questionsDescription: NoMessageValues;
  version: { readonly version: number };
  notSaved: NoMessageValues;
  versionNote: NoMessageValues;
  checklistNote: NoMessageValues;
  addQuestion: NoMessageValues;
  questionLimit: Max;
  columnQuestion: NoMessageValues;
  columnKey: NoMessageValues;
  columnType: NoMessageValues;
  columnRequired: NoMessageValues;
  columnShown: NoMessageValues;
  columnActions: NoMessageValues;
  required: NoMessageValues;
  optional: NoMessageValues;
  always: NoMessageValues;
  shownWhen: { readonly question: string; readonly operator: string; readonly values: string };
  choiceCount: { readonly count: number };
  textLimit: { readonly count: number };
  moveUp: { readonly label: string };
  moveDown: { readonly label: string };
  editQuestion: { readonly label: string };
  removeQuestion: { readonly label: string };
  removeChecklist: NoMessageValues;
  empty: NoMessageValues;
  problemsHeader: NoMessageValues;
  untitled: NoMessageValues;
}>({
  extractedLabel: {
    id: 'questionnaire.editor.extractedLabel',
    defaultMessage: 'Extracted data',
    description: "Label of the Queue Settings setting for what the person working an item can do with the document's extracted fields.",
  },
  extractedDescription: {
    id: 'questionnaire.editor.extractedDescription',
    defaultMessage: "What the person working an item can do with the document's extracted fields.",
    description: 'Description of the Extracted data setting.',
  },
  edit: { id: 'questionnaire.editor.edit', defaultMessage: 'Edit', description: 'Extracted data option: the fields can be corrected.' },
  editDescription: {
    id: 'questionnaire.editor.editDescription',
    defaultMessage: 'See and correct every field. The default.',
    description: 'Description of the Edit option of the Extracted data setting.',
  },
  viewOnly: {
    id: 'questionnaire.editor.viewOnly',
    defaultMessage: 'View only',
    description: 'Extracted data option: the fields are shown but cannot be changed.',
  },
  viewOnlyDescription: {
    id: 'questionnaire.editor.viewOnlyDescription',
    defaultMessage: "See the fields but don't change them, for approvals. Corrections and page regrouping are refused.",
    description: 'Description of the View only option of the Extracted data setting.',
  },
  hidden: { id: 'questionnaire.editor.hidden', defaultMessage: 'Hidden', description: 'Extracted data option: the fields are not shown.' },
  hiddenDescription: {
    id: 'questionnaire.editor.hiddenDescription',
    defaultMessage: 'See the document and the questions only. Corrections and page regrouping are refused.',
    description: 'Description of the Hidden option of the Extracted data setting.',
  },
  pagesLabel: {
    id: 'questionnaire.editor.pagesLabel',
    defaultMessage: 'Document pages',
    description: "Label of the Queue Settings setting for whether an item shows the document's pages.",
  },
  pagesDescription: {
    id: 'questionnaire.editor.pagesDescription',
    defaultMessage: "Whether an item shows the document's pages, for questions that don't need the document.",
    description: 'Description of the Document pages setting.',
  },
  shown: { id: 'questionnaire.editor.shown', defaultMessage: 'Shown', description: 'Document pages option: the pages are shown.' },
  shownDescription: {
    id: 'questionnaire.editor.shownDescription',
    defaultMessage: 'The pages are shown beside the questions. The default.',
    description: 'Description of the Shown option of the Document pages setting.',
  },
  notShown: {
    id: 'questionnaire.editor.notShown',
    defaultMessage: 'Not shown',
    description: 'Document pages option: the pages are not shown.',
  },
  notShownDescription: {
    id: 'questionnaire.editor.notShownDescription',
    defaultMessage: 'The item shows the questions and the reasons it was queued, and nothing of the document.',
    description: 'Description of the Not shown option of the Document pages setting.',
  },
  displayNote: {
    id: 'questionnaire.editor.displayNote',
    defaultMessage:
      "Hidden and Not shown change what the item displays. They aren't access control: a person's role still decides what they can open elsewhere.",
    description: 'Note under the Extracted data and Document pages settings. Hidden and Not shown are the names of two of their options.',
  },
  questionsHeader: {
    id: 'questionnaire.editor.questionsHeader',
    defaultMessage: 'Questions',
    description: "Heading of the list of a queue questionnaire's questions, in the Queue Settings dialog.",
  },
  questionsDescription: {
    id: 'questionnaire.editor.questionsDescription',
    defaultMessage: 'Asked on every item of this queue. The answers are passed to the steps after the review, by key.',
    description: "Description under the Questions heading of a queue's questionnaire.",
  },
  version: {
    id: 'questionnaire.editor.version',
    defaultMessage: 'Version {version, number}',
    description: "The questionnaire's current saved version, beside the Questions heading. {version} is its number.",
  },
  notSaved: {
    id: 'questionnaire.editor.notSaved',
    defaultMessage: 'Not saved yet',
    description: 'Beside the Questions heading when the queue has never saved a questionnaire.',
  },
  versionNote: {
    id: 'questionnaire.editor.versionNote',
    defaultMessage:
      'Saving a change makes a new version. It applies to items queued after the save; items already queued keep the version they were queued with.',
    description: "Note under a queue questionnaire's questions.",
  },
  checklistNote: {
    id: 'questionnaire.editor.checklistNote',
    defaultMessage:
      "This queue's checklist items are shown as yes/no questions check_1, check_2 and so on. The first save of the questionnaire makes them questions and replaces the checklist.",
    description:
      'Note on the questionnaire of a queue that has a checklist and has never saved a questionnaire. check_1 and check_2 are keys: keep them as they are.',
  },
  addQuestion: {
    id: 'questionnaire.editor.addQuestion',
    defaultMessage: 'Add question',
    description: 'Button that opens the question editor for a new question.',
  },
  questionLimit: {
    id: 'questionnaire.editor.questionLimit',
    defaultMessage: 'A questionnaire has at most {max, number} questions',
    description: 'Why Add question is unavailable. {max} is how many questions a questionnaire may have.',
  },
  columnQuestion: {
    id: 'questionnaire.editor.column.question',
    defaultMessage: 'Question',
    description: 'Column of the list of questions.',
  },
  columnKey: {
    id: 'questionnaire.editor.column.key',
    defaultMessage: 'Key',
    description: "Column of the list of questions: the answer's key.",
  },
  columnType: { id: 'questionnaire.editor.column.type', defaultMessage: 'Type', description: 'Column of the list of questions.' },
  columnRequired: {
    id: 'questionnaire.editor.column.required',
    defaultMessage: 'Required',
    description: 'Column of the list of questions.',
  },
  columnShown: {
    id: 'questionnaire.editor.column.shown',
    defaultMessage: 'Shown',
    description: 'Column of the list of questions: when the question is shown.',
  },
  columnActions: {
    id: 'questionnaire.editor.column.actions',
    defaultMessage: 'Actions',
    description: 'Column of the list of questions: move, edit, remove.',
  },
  required: {
    id: 'questionnaire.editor.required',
    defaultMessage: 'Required',
    description: 'Required column: the question must be answered.',
  },
  optional: {
    id: 'questionnaire.editor.optional',
    defaultMessage: 'Optional',
    description: 'Required column: the question may be left unanswered.',
  },
  always: {
    id: 'questionnaire.editor.always',
    defaultMessage: 'Always',
    description: 'Shown column: the question has no Show when condition.',
  },
  shownWhen: {
    id: 'questionnaire.editor.shownWhen',
    defaultMessage: 'When {question} {operator} {values}',
    description:
      'Shown column for a question with a Show when condition. {question} is the earlier question, {operator} is "is", "is not" or "is one of", and {values} the answers compared with.',
  },
  choiceCount: {
    id: 'questionnaire.editor.choiceCount',
    defaultMessage: '{count, plural, one {# choice} other {# choices}}',
    description: 'Under a choice question in the list of questions. {count} is how many choices it has.',
  },
  textLimit: {
    id: 'questionnaire.editor.textLimit',
    defaultMessage: 'Up to {count, number} characters',
    description: 'Under a text question in the list of questions. {count} is the longest answer allowed.',
  },
  moveUp: {
    id: 'questionnaire.editor.moveUp',
    defaultMessage: 'Move {label} up',
    description: 'Screen-reader name of a button. {label} is the question.',
  },
  moveDown: {
    id: 'questionnaire.editor.moveDown',
    defaultMessage: 'Move {label} down',
    description: 'Screen-reader name of a button. {label} is the question.',
  },
  editQuestion: {
    id: 'questionnaire.editor.editQuestion',
    defaultMessage: 'Edit {label}',
    description: 'Screen-reader name of a button. {label} is the question.',
  },
  removeQuestion: {
    id: 'questionnaire.editor.removeQuestion',
    defaultMessage: 'Remove {label}',
    description: 'Screen-reader name of a button. {label} is the question.',
  },
  removeChecklist: {
    id: 'questionnaire.editor.removeChecklist',
    defaultMessage: 'A checklist item becomes a question on the first save. Remove it after saving.',
    description: "Why Remove is unavailable on a question made from one of the queue's checklist items.",
  },
  empty: {
    id: 'questionnaire.editor.empty',
    defaultMessage: "No questions. Add one to ask it on every item of this queue; without any, the queue's items ask nothing.",
    description: 'Shown in the list of questions when the questionnaire has none.',
  },
  problemsHeader: {
    id: 'questionnaire.editor.problemsHeader',
    defaultMessage: 'Fix the questions marked below before saving.',
    description: 'Error above the list of questions when one of them would be refused.',
  },
  untitled: {
    id: 'questionnaire.editor.untitled',
    defaultMessage: '(untitled)',
    description: 'Shown in the list of questions for a question with no text yet.',
  },
});

/** "When approve_change is No": the Shown column of a question. */
const shownText = (question: DraftQuestion, all: readonly DraftQuestion[], intl: IntlShape): string => {
  const condition = question.showWhen;
  const source = condition && all.find((q) => q.uid === condition.question);
  if (!condition || !source) return intl.formatMessage(messages.always);
  const values = condition.values
    .map((v) =>
      typeof v === 'boolean'
        ? intl.formatMessage(v ? yesNoMessages.yes : yesNoMessages.no)
        : (source.choices.find((c) => c.uid === v)?.label ?? String(v)),
    )
    .join(', ');
  return intl.formatMessage(messages.shownWhen, {
    question: source.key,
    operator: intl.formatMessage(operatorMessages[condition.operator]),
    values,
  });
};

interface QuestionnaireEditorProps {
  questions: DraftQuestion[];
  onQuestionsChange: (questions: DraftQuestion[]) => void;
  extractedData: ExtractedDataMode;
  onExtractedDataChange: (mode: ExtractedDataMode) => void;
  documentPages: DocumentPagesMode;
  onDocumentPagesChange: (mode: DocumentPagesMode) => void;
  /** The queue's saved questionnaire version; null when it has none yet. */
  version: number | null;
  /** Whether a question is open in the question editor, so the dialog can hold its Save. */
  onEditingChange?: (editing: boolean) => void;
}

const QuestionnaireEditor = ({
  questions,
  onQuestionsChange,
  extractedData,
  onExtractedDataChange,
  documentPages,
  onDocumentPagesChange,
  version,
  onEditingChange,
}: QuestionnaireEditorProps): React.JSX.Element => {
  const intl = useIntl();
  // The question open in the editor: an existing one, or a new one not yet in the list.
  const [editing, setEditing] = useState<{ question: DraftQuestion; isNew: boolean } | null>(null);

  const problems = draftProblems(questions);
  const anyProblem = Object.keys(problems).length > 0;
  const fromChecklist = questions.some((q) => q.fromChecklist);

  const open = (next: { question: DraftQuestion; isNew: boolean } | null) => {
    setEditing(next);
    onEditingChange?.(next !== null);
  };
  const finish = (question: DraftQuestion) => {
    if (editing?.isNew) onQuestionsChange([...questions, question]);
    else onQuestionsChange(questions.map((q) => (q.uid === question.uid ? question : q)));
    open(null);
  };
  const labelOf = (q: DraftQuestion) => q.label || q.key || intl.formatMessage(messages.untitled);

  return (
    <SpaceBetween size="l">
      <FormField
        label={intl.formatMessage(messages.extractedLabel)}
        description={intl.formatMessage(messages.extractedDescription)}
        stretch
      >
        <Tiles
          value={extractedData}
          onChange={({ detail }) => onExtractedDataChange(detail.value as ExtractedDataMode)}
          items={[
            { value: 'edit', label: intl.formatMessage(messages.edit), description: intl.formatMessage(messages.editDescription) },
            {
              value: 'view_only',
              label: intl.formatMessage(messages.viewOnly),
              description: intl.formatMessage(messages.viewOnlyDescription),
            },
            { value: 'hidden', label: intl.formatMessage(messages.hidden), description: intl.formatMessage(messages.hiddenDescription) },
          ]}
        />
      </FormField>
      <FormField
        label={intl.formatMessage(messages.pagesLabel)}
        description={intl.formatMessage(messages.pagesDescription)}
        constraintText={intl.formatMessage(messages.displayNote)}
        stretch
      >
        <Tiles
          value={documentPages}
          onChange={({ detail }) => onDocumentPagesChange(detail.value as DocumentPagesMode)}
          items={[
            { value: 'shown', label: intl.formatMessage(messages.shown), description: intl.formatMessage(messages.shownDescription) },
            {
              value: 'not_shown',
              label: intl.formatMessage(messages.notShown),
              description: intl.formatMessage(messages.notShownDescription),
            },
          ]}
        />
      </FormField>
      {editing ? (
        <QuestionForm
          key={editing.question.uid}
          question={editing.question}
          questions={questions}
          isNew={editing.isNew}
          onDone={finish}
          onCancel={() => open(null)}
        />
      ) : (
        <SpaceBetween size="s">
          {fromChecklist && (
            <Alert type="info">
              <FormattedMessage {...messages.checklistNote} />
            </Alert>
          )}
          {anyProblem && (
            <Alert type="error">
              <FormattedMessage {...messages.problemsHeader} />
            </Alert>
          )}
          <Table
            variant="embedded"
            items={questions}
            trackBy="uid"
            header={
              <Header
                variant="h3"
                counter={`(${questions.length}/${MAX_QUESTIONS})`}
                description={intl.formatMessage(messages.questionsDescription)}
                info={
                  <Box variant="small" color="text-body-secondary">
                    {version != null ? (
                      <FormattedMessage {...messages.version} values={{ version }} />
                    ) : (
                      <FormattedMessage {...messages.notSaved} />
                    )}
                  </Box>
                }
                actions={
                  <Button
                    iconName="add-plus"
                    disabled={questions.length >= MAX_QUESTIONS}
                    disabledReason={
                      questions.length >= MAX_QUESTIONS ? intl.formatMessage(messages.questionLimit, { max: MAX_QUESTIONS }) : undefined
                    }
                    onClick={() => open({ question: blankQuestion(questions.map((q) => q.key)), isNew: true })}
                  >
                    <FormattedMessage {...messages.addQuestion} />
                  </Button>
                }
              >
                <FormattedMessage {...messages.questionsHeader} />
              </Header>
            }
            empty={
              <Box textAlign="center" color="text-body-secondary">
                <FormattedMessage {...messages.empty} />
              </Box>
            }
            columnDefinitions={[
              {
                id: 'question',
                header: intl.formatMessage(messages.columnQuestion),
                cell: (q) => (
                  <SpaceBetween size="xxxs">
                    <Box fontWeight="bold">{labelOf(q)}</Box>
                    {(q.type === 'choice' || q.type === 'multi_choice') && (
                      <Box variant="small">
                        <FormattedMessage {...messages.choiceCount} values={{ count: q.choices.length }} />
                      </Box>
                    )}
                    {q.type === 'text' && (
                      <Box variant="small">
                        <FormattedMessage {...messages.textLimit} values={{ count: Number(q.maxLength) || 2000 }} />
                      </Box>
                    )}
                    {(problems[q.uid] ?? []).map((p) => (
                      <StatusIndicator key={p} type="error">
                        {intl.formatMessage(problemMessages[p])}
                      </StatusIndicator>
                    ))}
                  </SpaceBetween>
                ),
              },
              { id: 'key', header: intl.formatMessage(messages.columnKey), cell: (q) => <Box variant="code">{q.key}</Box> },
              {
                id: 'type',
                header: intl.formatMessage(messages.columnType),
                cell: (q) => intl.formatMessage(questionTypeMessages[q.type]),
              },
              {
                id: 'required',
                header: intl.formatMessage(messages.columnRequired),
                cell: (q) => intl.formatMessage(q.required ? messages.required : messages.optional),
              },
              { id: 'shown', header: intl.formatMessage(messages.columnShown), cell: (q) => shownText(q, questions, intl) },
              {
                id: 'actions',
                header: intl.formatMessage(messages.columnActions),
                cell: (q) => {
                  const i = questions.findIndex((x) => x.uid === q.uid);
                  const label = labelOf(q);
                  return (
                    <SpaceBetween direction="horizontal" size="xxs">
                      <Button
                        variant="icon"
                        iconName="angle-up"
                        disabled={i === 0}
                        ariaLabel={intl.formatMessage(messages.moveUp, { label })}
                        onClick={() => onQuestionsChange(moved(questions, q.uid, -1))}
                      />
                      <Button
                        variant="icon"
                        iconName="angle-down"
                        disabled={i === questions.length - 1}
                        ariaLabel={intl.formatMessage(messages.moveDown, { label })}
                        onClick={() => onQuestionsChange(moved(questions, q.uid, 1))}
                      />
                      <Button
                        variant="icon"
                        iconName="edit"
                        ariaLabel={intl.formatMessage(messages.editQuestion, { label })}
                        onClick={() => open({ question: q, isNew: false })}
                      />
                      <Button
                        variant="icon"
                        iconName="remove"
                        ariaLabel={intl.formatMessage(messages.removeQuestion, { label })}
                        disabled={q.fromChecklist}
                        disabledReason={q.fromChecklist ? intl.formatMessage(messages.removeChecklist) : undefined}
                        onClick={() => onQuestionsChange(questions.filter((x) => x.uid !== q.uid))}
                      />
                    </SpaceBetween>
                  );
                },
              },
            ]}
          />
          <Alert type="info">
            <FormattedMessage {...messages.versionNote} />
          </Alert>
        </SpaceBetween>
      )}
    </SpaceBetween>
  );
};

export default QuestionnaireEditor;
