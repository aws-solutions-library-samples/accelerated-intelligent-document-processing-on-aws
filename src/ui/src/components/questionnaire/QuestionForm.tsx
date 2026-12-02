// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// One question of a queue's questionnaire, as an Admin adds or edits it in the queue's
// settings: its type, label, key, help text, whether it is required, its choices (for
// the two choice types), its length (text) or range (number), and an optional Show when
// condition on one earlier yes/no or choice question. The key is generated from the
// label until it is edited, and can't change once the question is saved in a version;
// a saved question keeps its type too. The question is checked when the Admin presses
// Add question or Update question; the service checks it again on save.
import React, { useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import type { MultiselectProps, SelectProps } from '@cloudscape-design/components';
import {
  Box,
  Button,
  Checkbox,
  ColumnLayout,
  Container,
  FormField,
  Header,
  Input,
  Multiselect,
  Select,
  SpaceBetween,
  Textarea,
} from '@cloudscape-design/components';

import {
  MAX_CHOICES,
  MAX_HELP_LENGTH,
  MAX_LABEL_LENGTH,
  MAX_TEXT_LENGTH,
  QUESTION_TYPES,
  SHOW_WHEN_OPERATORS,
  type QuestionType,
  type ShowWhenOperator,
} from './questionnaire';
import {
  blankChoice,
  choiceWithLabel,
  conditionSources,
  draftProblems,
  otherKeys,
  withLabel,
  type DraftCondition,
  type DraftProblem,
  type DraftQuestion,
} from './questionnaire-draft';

type Max = { readonly max: number };

/** The question types' names, also the editor's Type column. */
export const questionTypeMessages = defineMessages<Record<QuestionType, NoMessageValues>>({
  yes_no: {
    id: 'questionnaire.type.yesNo',
    defaultMessage: 'Yes / No',
    description: 'Name of the question type answered with Yes or No, in the questionnaire editor of the Queue Settings dialog.',
  },
  choice: {
    id: 'questionnaire.type.choice',
    defaultMessage: 'Choice',
    description: 'Name of the question type answered by choosing one item of a list, in the questionnaire editor.',
  },
  multi_choice: {
    id: 'questionnaire.type.multiChoice',
    defaultMessage: 'Multiple choice',
    description: 'Name of the question type answered by ticking any number of items of a list, in the questionnaire editor.',
  },
  text: {
    id: 'questionnaire.type.text',
    defaultMessage: 'Text',
    description: 'Name of the question type answered with typed text, in the questionnaire editor.',
  },
  number: {
    id: 'questionnaire.type.number',
    defaultMessage: 'Number',
    description: 'Name of the question type answered with a number, in the questionnaire editor.',
  },
  date: {
    id: 'questionnaire.type.date',
    defaultMessage: 'Date',
    description: 'Name of the question type answered with a date, in the questionnaire editor.',
  },
});

/** The Show when operators' names, also the editor's Shown column. */
export const operatorMessages = defineMessages<Record<ShowWhenOperator, NoMessageValues>>({
  is: {
    id: 'questionnaire.operator.is',
    defaultMessage: 'is',
    description: 'Show when operator: the earlier answer equals the value chosen. Shown in a list between the question and the value.',
  },
  is_not: {
    id: 'questionnaire.operator.isNot',
    defaultMessage: 'is not',
    description: 'Show when operator: the earlier answer is given and differs from the value chosen.',
  },
  is_one_of: {
    id: 'questionnaire.operator.isOneOf',
    defaultMessage: 'is one of',
    description: 'Show when operator: the earlier answer is one of the values chosen.',
  },
});

/** Yes and No, as the values of a yes/no question. */
export const yesNoMessages = defineMessages<{ yes: NoMessageValues; no: NoMessageValues }>({
  yes: { id: 'questionnaire.answer.yes', defaultMessage: 'Yes', description: 'The Yes answer of a yes/no question.' },
  no: { id: 'questionnaire.answer.no', defaultMessage: 'No', description: 'The No answer of a yes/no question.' },
});

/** What each problem of a question says. */
export const problemMessages = defineMessages<Record<DraftProblem, NoMessageValues>>({
  labelRequired: {
    id: 'questionnaire.problem.labelRequired',
    defaultMessage: 'Enter the question.',
    description: 'Error under the Question field of the question editor when it is empty.',
  },
  labelTooLong: {
    id: 'questionnaire.problem.labelTooLong',
    defaultMessage: 'Keep the question to 200 characters.',
    description: 'Error under the Question field of the question editor when it is too long.',
  },
  keyRule: {
    id: 'questionnaire.problem.keyRule',
    defaultMessage: 'Lowercase letters, digits and "_", starting with a letter (up to 40 characters).',
    description: 'Error under the Key field of the question editor. The quoted character is the only punctuation a key may hold: keep it.',
  },
  keyTaken: {
    id: 'questionnaire.problem.keyTaken',
    defaultMessage: 'Another question has this key.',
    description: 'Error under the Key field of the question editor when another question has the same key.',
  },
  helpTooLong: {
    id: 'questionnaire.problem.helpTooLong',
    defaultMessage: 'Keep the help text to 500 characters.',
    description: 'Error under the Help text field of the question editor.',
  },
  choicesRequired: {
    id: 'questionnaire.problem.choicesRequired',
    defaultMessage: 'Add at least one choice.',
    description: 'Error under the Choices of a choice question with none.',
  },
  tooManyChoices: {
    id: 'questionnaire.problem.tooManyChoices',
    defaultMessage: 'Keep it to 20 choices.',
    description: 'Error under the Choices of a choice question with more than allowed.',
  },
  choiceLabelRequired: {
    id: 'questionnaire.problem.choiceLabelRequired',
    defaultMessage: 'Enter every choice.',
    description: 'Error under the Choices of a choice question when one of them is empty.',
  },
  choiceLabelTooLong: {
    id: 'questionnaire.problem.choiceLabelTooLong',
    defaultMessage: 'Keep each choice to 200 characters.',
    description: 'Error under the Choices of a choice question when one of them is too long.',
  },
  choiceKeyRule: {
    id: 'questionnaire.problem.choiceKeyRule',
    defaultMessage: 'Each choice key: lowercase letters, digits and "_", starting with a letter (up to 40 characters).',
    description: 'Error under the Choices of a choice question when a choice key breaks the rule. Keep the quoted character.',
  },
  choiceKeyTaken: {
    id: 'questionnaire.problem.choiceKeyTaken',
    defaultMessage: 'Two choices have the same key.',
    description: 'Error under the Choices of a choice question when two choice keys are the same.',
  },
  maxLengthRange: {
    id: 'questionnaire.problem.maxLengthRange',
    defaultMessage: 'Enter a whole number from 1 to 2,000, or leave it empty.',
    description: 'Error under the Longest answer field of a text question.',
  },
  minimumNumber: {
    id: 'questionnaire.problem.minimumNumber',
    defaultMessage: 'Enter a number, or leave it empty.',
    description: 'Error under the Minimum field of a number question.',
  },
  maximumNumber: {
    id: 'questionnaire.problem.maximumNumber',
    defaultMessage: 'Enter a number, or leave it empty.',
    description: 'Error under the Maximum field of a number question.',
  },
  rangeOrder: {
    id: 'questionnaire.problem.rangeOrder',
    defaultMessage: 'The minimum is larger than the maximum.',
    description: 'Error under the Minimum and Maximum fields of a number question.',
  },
  showWhenEarlier: {
    id: 'questionnaire.problem.showWhenEarlier',
    defaultMessage: 'Show when must read an earlier Yes / No or Choice question. Choose another, or move this question down.',
    description:
      'Error on a question whose Show when condition reads a question that is no longer earlier, or no longer one of those types.',
  },
  showWhenValue: {
    id: 'questionnaire.problem.showWhenValue',
    defaultMessage: 'Choose the answer it depends on ("is" and "is not" take one).',
    description:
      'Error under the Show when condition of a question with no value chosen, or more than one for is and is not. Keep the quoted words.',
  },
});

const messages = defineMessages<{
  addTitle: NoMessageValues;
  editTitle: NoMessageValues;
  typeLabel: NoMessageValues;
  typeLocked: NoMessageValues;
  labelLabel: NoMessageValues;
  labelConstraint: Max;
  keyLabel: NoMessageValues;
  keyDescription: NoMessageValues;
  keyLocked: NoMessageValues;
  keyChecklist: NoMessageValues;
  helpLabel: NoMessageValues;
  helpConstraint: Max;
  requiredLabel: NoMessageValues;
  requiredText: NoMessageValues;
  choicesLabel: NoMessageValues;
  choicesConstraint: Max;
  choiceLabel: { readonly n: number };
  choiceKey: { readonly n: number };
  removeChoice: { readonly n: number };
  addChoice: NoMessageValues;
  choiceLimit: Max;
  multilineText: NoMessageValues;
  maxLengthLabel: NoMessageValues;
  maxLengthConstraint: Max;
  minimumLabel: NoMessageValues;
  maximumLabel: NoMessageValues;
  rangeConstraint: NoMessageValues;
  showLabel: NoMessageValues;
  showAlways: NoMessageValues;
  showWhen: NoMessageValues;
  noSources: NoMessageValues;
  sourceLabel: NoMessageValues;
  operatorLabel: NoMessageValues;
  valueLabel: NoMessageValues;
  valuePlaceholder: NoMessageValues;
  cancel: NoMessageValues;
  add: NoMessageValues;
  update: NoMessageValues;
}>({
  addTitle: {
    id: 'questionnaire.form.addTitle',
    defaultMessage: 'Add question',
    description: 'Heading of the question editor when it adds a question to a queue questionnaire.',
  },
  editTitle: {
    id: 'questionnaire.form.editTitle',
    defaultMessage: 'Edit question',
    description: 'Heading of the question editor when it edits a question of a queue questionnaire.',
  },
  typeLabel: {
    id: 'questionnaire.form.type',
    defaultMessage: 'Type',
    description: "Label of the question editor's list of question types.",
  },
  typeLocked: {
    id: 'questionnaire.form.typeLocked',
    defaultMessage: 'A saved question keeps its type. To ask another type, add a new question.',
    description: 'Text under the Type field of a question already saved in a questionnaire version.',
  },
  labelLabel: {
    id: 'questionnaire.form.label',
    defaultMessage: 'Question',
    description: "Label of the question editor's field for the question as the person answering reads it.",
  },
  labelConstraint: {
    id: 'questionnaire.form.labelConstraint',
    defaultMessage: 'Up to {max, number} characters.',
    description: 'Text under the Question field. {max} is the longest question allowed.',
  },
  keyLabel: {
    id: 'questionnaire.form.key',
    defaultMessage: 'Key',
    description: "Label of the question editor's field for the question's key.",
  },
  keyDescription: {
    id: 'questionnaire.form.keyDescription',
    defaultMessage:
      'The steps after the review read the answer by this key. Generated from the question; it can be changed until the questionnaire is saved.',
    description: 'Description of the Key field of the question editor.',
  },
  keyLocked: {
    id: 'questionnaire.form.keyLocked',
    defaultMessage: 'This question is saved, so its key is fixed.',
    description: 'Text under the Key field of a question already saved in a questionnaire version.',
  },
  keyChecklist: {
    id: 'questionnaire.form.keyChecklist',
    defaultMessage: "One of the queue's checklist items: its key is fixed.",
    description: "Text under the Key field of a question made from one of the queue's checklist items (keys check_1, check_2, ...).",
  },
  helpLabel: {
    id: 'questionnaire.form.help',
    defaultMessage: 'Help text (optional)',
    description: "Label of the question editor's field for help text shown under the question.",
  },
  helpConstraint: {
    id: 'questionnaire.form.helpConstraint',
    defaultMessage: 'Shown under the question. Up to {max, number} characters.',
    description: 'Text under the Help text field. {max} is the longest help text allowed.',
  },
  requiredLabel: {
    id: 'questionnaire.form.required',
    defaultMessage: 'Required',
    description: "Label of the question editor's checkbox that makes an answer required.",
  },
  requiredText: {
    id: 'questionnaire.form.requiredText',
    defaultMessage: 'The question must be answered before Submit. A question hidden by Show when is never required.',
    description: 'Text beside the Required checkbox. Submit is the name of the button that finishes a review.',
  },
  choicesLabel: {
    id: 'questionnaire.form.choices',
    defaultMessage: 'Choices',
    description: "Label of the question editor's list of choices.",
  },
  choicesConstraint: {
    id: 'questionnaire.form.choicesConstraint',
    defaultMessage:
      'Up to {max, number} choices. Each has a key, generated from its text, that the answer holds; it can be changed until the questionnaire is saved.',
    description: 'Text under the Choices of a choice question. {max} is how many choices a question may have.',
  },
  choiceLabel: {
    id: 'questionnaire.form.choiceLabel',
    defaultMessage: 'Choice {n, number}',
    description: 'Screen-reader name of the text field of one choice. {n} is its position in the list, from 1.',
  },
  choiceKey: {
    id: 'questionnaire.form.choiceKey',
    defaultMessage: 'Key of choice {n, number}',
    description: 'Screen-reader name of the key field of one choice. {n} is its position in the list, from 1.',
  },
  removeChoice: {
    id: 'questionnaire.form.removeChoice',
    defaultMessage: 'Remove choice {n, number}',
    description: 'Screen-reader name of the button that removes one choice. {n} is its position in the list, from 1.',
  },
  addChoice: {
    id: 'questionnaire.form.addChoice',
    defaultMessage: 'Add choice',
    description: 'Button that adds a choice to a choice question.',
  },
  choiceLimit: {
    id: 'questionnaire.form.choiceLimit',
    defaultMessage: 'A question has at most {max, number} choices',
    description: 'Why Add choice is unavailable. {max} is how many choices a question may have.',
  },
  multilineText: {
    id: 'questionnaire.form.multiline',
    defaultMessage: 'Several lines',
    description: 'Checkbox of a text question: the answer is typed in a box of several lines rather than one.',
  },
  maxLengthLabel: {
    id: 'questionnaire.form.maxLength',
    defaultMessage: 'Longest answer (characters)',
    description: "Label of a text question's field for the longest answer allowed.",
  },
  maxLengthConstraint: {
    id: 'questionnaire.form.maxLengthConstraint',
    defaultMessage: 'From 1 to {max, number}. Empty: {max, number}.',
    description: 'Text under the Longest answer field. {max} is the longest text answer the service accepts.',
  },
  minimumLabel: {
    id: 'questionnaire.form.minimum',
    defaultMessage: 'Minimum (optional)',
    description: "Label of a number question's smallest answer.",
  },
  maximumLabel: {
    id: 'questionnaire.form.maximum',
    defaultMessage: 'Maximum (optional)',
    description: "Label of a number question's largest answer.",
  },
  rangeConstraint: {
    id: 'questionnaire.form.rangeConstraint',
    defaultMessage: 'An answer outside the range is refused.',
    description: 'Text under the Minimum and Maximum fields of a number question.',
  },
  showLabel: {
    id: 'questionnaire.form.show',
    defaultMessage: 'Show',
    description:
      "Label of the question editor's choice between always showing the question and showing it only when an earlier answer says so.",
  },
  showAlways: {
    id: 'questionnaire.form.showAlways',
    defaultMessage: 'Always',
    description: 'Option of the Show field: the question is always shown.',
  },
  showWhen: {
    id: 'questionnaire.form.showWhen',
    defaultMessage: 'Only when',
    description: 'Option of the Show field: the question is shown only when an earlier answer meets a condition.',
  },
  noSources: {
    id: 'questionnaire.form.noSources',
    defaultMessage: 'Only an earlier Yes / No or Choice question can decide when this one is shown.',
    description: 'Text under the Show field when no earlier question can be used in a condition.',
  },
  sourceLabel: {
    id: 'questionnaire.form.source',
    defaultMessage: 'Earlier question',
    description: 'Label of the question a Show when condition reads.',
  },
  operatorLabel: {
    id: 'questionnaire.form.operator',
    defaultMessage: 'Condition',
    description: 'Label of the Show when operator (is, is not, is one of).',
  },
  valueLabel: {
    id: 'questionnaire.form.value',
    defaultMessage: 'Answer',
    description: 'Label of the answer or answers a Show when condition compares with.',
  },
  valuePlaceholder: {
    id: 'questionnaire.form.valuePlaceholder',
    defaultMessage: 'Choose an answer',
    description: 'Placeholder of the answer a Show when condition compares with, before one is chosen.',
  },
  cancel: {
    id: 'questionnaire.form.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the question editor without keeping its changes.',
  },
  add: {
    id: 'questionnaire.form.add',
    defaultMessage: 'Add question',
    description: 'Button that adds the question being edited to the questionnaire.',
  },
  update: {
    id: 'questionnaire.form.update',
    defaultMessage: 'Update question',
    description: "Button that keeps the changes to the question being edited. The queue itself is saved with the dialog's Save.",
  },
});

interface QuestionFormProps {
  question: DraftQuestion;
  /** Every question of the questionnaire as it stands (the one edited at its place, or absent when new). */
  questions: readonly DraftQuestion[];
  isNew: boolean;
  onDone: (question: DraftQuestion) => void;
  onCancel: () => void;
}

const isChoiceType = (type: QuestionType): boolean => type === 'choice' || type === 'multi_choice';

const QuestionForm = ({ question, questions, isNew, onDone, onCancel }: QuestionFormProps): React.JSX.Element => {
  const intl = useIntl();
  const [draft, setDraft] = useState<DraftQuestion>(question);
  const [submitted, setSubmitted] = useState(false);

  // The questionnaire with this question in its place, so keys and conditions are checked against the others.
  const all = isNew ? [...questions, draft] : questions.map((q) => (q.uid === draft.uid ? draft : q));
  const problems = draftProblems(all)[draft.uid] ?? [];
  const sources = conditionSources(all, draft.uid);
  const shown = (p: DraftProblem[]) =>
    submitted ? p.filter((x) => problems.includes(x)).map((x) => intl.formatMessage(problemMessages[x])) : [];
  const errorOf = (...p: DraftProblem[]) => shown(p).join(' ') || undefined;

  const update = (patch: Partial<DraftQuestion>) => setDraft((d) => ({ ...d, ...patch }));
  const setType = (type: QuestionType) =>
    setDraft((d) => ({ ...d, type, choices: isChoiceType(type) ? (d.choices.length ? d.choices : [blankChoice([])]) : [] }));
  const setChoiceLabel = (i: number, label: string) =>
    setDraft((d) => ({
      ...d,
      choices: d.choices.map((c, j) =>
        j === i
          ? choiceWithLabel(
              c,
              label,
              d.choices.filter((_, k) => k !== i).map((x) => x.key),
            )
          : c,
      ),
    }));
  const setChoiceKey = (i: number, key: string) =>
    setDraft((d) => ({ ...d, choices: d.choices.map((c, j) => (j === i ? { ...c, key, keyEdited: true } : c)) }));
  const setCondition = (patch: Partial<DraftCondition> | null) =>
    setDraft((d) => {
      if (patch === null) return { ...d, showWhen: null };
      const base: DraftCondition = d.showWhen ?? { question: sources[0]?.uid ?? '', operator: 'is', values: [] };
      const next = { ...base, ...patch };
      // A new source question, or a single-value operator, starts the values again.
      if (patch.question && patch.question !== base.question) next.values = [];
      if (patch.operator && patch.operator !== 'is_one_of') next.values = next.values.slice(0, 1);
      return { ...d, showWhen: next };
    });

  const done = () => {
    setSubmitted(true);
    if (problems.length === 0) onDone({ ...draft, label: draft.label.trim(), help: draft.help.trim() });
  };

  const typeOptions: SelectProps.Option[] = QUESTION_TYPES.map((t) => ({ value: t, label: intl.formatMessage(questionTypeMessages[t]) }));
  const source = draft.showWhen ? all.find((q) => q.uid === draft.showWhen?.question) : undefined;
  const valueOptions: SelectProps.Option[] = !source
    ? []
    : source.type === 'yes_no'
      ? [
          { value: 'true', label: intl.formatMessage(yesNoMessages.yes) },
          { value: 'false', label: intl.formatMessage(yesNoMessages.no) },
        ]
      : source.choices.map((c) => ({ value: c.uid, label: c.label || c.key }));
  const toOptionValue = (v: boolean | string) => (typeof v === 'boolean' ? String(v) : v);
  const fromOptionValue = (v: string | undefined): boolean | string => (source?.type === 'yes_no' ? v === 'true' : (v ?? ''));
  const selectedValues = (draft.showWhen?.values ?? [])
    .map((v) => valueOptions.find((o) => o.value === toOptionValue(v)))
    .filter((o): o is SelectProps.Option => !!o);

  return (
    <Container
      header={
        <Header variant="h3">
          <FormattedMessage {...(isNew ? messages.addTitle : messages.editTitle)} />
        </Header>
      }
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onCancel}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            <Button onClick={done}>
              <FormattedMessage {...(isNew ? messages.add : messages.update)} />
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        <FormField
          label={intl.formatMessage(messages.typeLabel)}
          constraintText={draft.locked && !draft.fromChecklist ? intl.formatMessage(messages.typeLocked) : undefined}
        >
          <Select
            selectedOption={typeOptions.find((o) => o.value === draft.type) ?? null}
            options={typeOptions}
            disabled={draft.locked}
            onChange={({ detail }) => setType(detail.selectedOption.value as QuestionType)}
          />
        </FormField>
        <FormField
          label={intl.formatMessage(messages.labelLabel)}
          constraintText={intl.formatMessage(messages.labelConstraint, { max: MAX_LABEL_LENGTH })}
          errorText={errorOf('labelRequired', 'labelTooLong')}
          stretch
        >
          <Input value={draft.label} onChange={({ detail }) => setDraft((d) => withLabel(d, detail.value, otherKeys(all, d.uid)))} />
        </FormField>
        <FormField
          label={intl.formatMessage(messages.keyLabel)}
          description={intl.formatMessage(messages.keyDescription)}
          constraintText={
            draft.fromChecklist
              ? intl.formatMessage(messages.keyChecklist)
              : draft.locked
                ? intl.formatMessage(messages.keyLocked)
                : undefined
          }
          errorText={errorOf('keyRule', 'keyTaken')}
        >
          <Input value={draft.key} disabled={draft.locked} onChange={({ detail }) => update({ key: detail.value, keyEdited: true })} />
        </FormField>
        <FormField
          label={intl.formatMessage(messages.helpLabel)}
          constraintText={intl.formatMessage(messages.helpConstraint, { max: MAX_HELP_LENGTH })}
          errorText={errorOf('helpTooLong')}
          stretch
        >
          <Textarea value={draft.help} rows={2} onChange={({ detail }) => update({ help: detail.value })} />
        </FormField>
        {isChoiceType(draft.type) && (
          <FormField
            label={intl.formatMessage(messages.choicesLabel)}
            constraintText={intl.formatMessage(messages.choicesConstraint, { max: MAX_CHOICES })}
            errorText={errorOf(
              'choicesRequired',
              'tooManyChoices',
              'choiceLabelRequired',
              'choiceLabelTooLong',
              'choiceKeyRule',
              'choiceKeyTaken',
            )}
            stretch
          >
            <SpaceBetween size="xs">
              {draft.choices.map((choice, i) => (
                <ColumnLayout key={choice.uid} columns={3}>
                  <Input
                    value={choice.label}
                    ariaLabel={intl.formatMessage(messages.choiceLabel, { n: i + 1 })}
                    onChange={({ detail }) => setChoiceLabel(i, detail.value)}
                  />
                  <Input
                    value={choice.key}
                    disabled={choice.locked}
                    ariaLabel={intl.formatMessage(messages.choiceKey, { n: i + 1 })}
                    onChange={({ detail }) => setChoiceKey(i, detail.value)}
                  />
                  <Button
                    variant="icon"
                    iconName="close"
                    ariaLabel={intl.formatMessage(messages.removeChoice, { n: i + 1 })}
                    onClick={() => update({ choices: draft.choices.filter((_, j) => j !== i) })}
                  />
                </ColumnLayout>
              ))}
              <Button
                iconName="add-plus"
                disabled={draft.choices.length >= MAX_CHOICES}
                disabledReason={
                  draft.choices.length >= MAX_CHOICES ? intl.formatMessage(messages.choiceLimit, { max: MAX_CHOICES }) : undefined
                }
                onClick={() => update({ choices: [...draft.choices, blankChoice(draft.choices.map((c) => c.key))] })}
              >
                <FormattedMessage {...messages.addChoice} />
              </Button>
            </SpaceBetween>
          </FormField>
        )}
        {draft.type === 'text' && (
          <ColumnLayout columns={2}>
            <Box padding={{ top: 'l' }}>
              <Checkbox checked={draft.multiline} onChange={({ detail }) => update({ multiline: detail.checked })}>
                <FormattedMessage {...messages.multilineText} />
              </Checkbox>
            </Box>
            <FormField
              label={intl.formatMessage(messages.maxLengthLabel)}
              constraintText={intl.formatMessage(messages.maxLengthConstraint, { max: MAX_TEXT_LENGTH })}
              errorText={errorOf('maxLengthRange')}
            >
              <Input
                type="number"
                inputMode="numeric"
                value={draft.maxLength}
                onChange={({ detail }) => update({ maxLength: detail.value })}
              />
            </FormField>
          </ColumnLayout>
        )}
        {draft.type === 'number' && (
          <ColumnLayout columns={2}>
            <FormField
              label={intl.formatMessage(messages.minimumLabel)}
              constraintText={intl.formatMessage(messages.rangeConstraint)}
              errorText={errorOf('minimumNumber', 'rangeOrder')}
            >
              <Input type="number" value={draft.minimum} onChange={({ detail }) => update({ minimum: detail.value })} />
            </FormField>
            <FormField label={intl.formatMessage(messages.maximumLabel)} errorText={errorOf('maximumNumber')}>
              <Input type="number" value={draft.maximum} onChange={({ detail }) => update({ maximum: detail.value })} />
            </FormField>
          </ColumnLayout>
        )}
        <FormField label={intl.formatMessage(messages.requiredLabel)}>
          <Checkbox checked={draft.required} onChange={({ detail }) => update({ required: detail.checked })}>
            <FormattedMessage {...messages.requiredText} />
          </Checkbox>
        </FormField>
        <FormField
          label={intl.formatMessage(messages.showLabel)}
          constraintText={sources.length === 0 ? intl.formatMessage(messages.noSources) : undefined}
          errorText={errorOf('showWhenEarlier', 'showWhenValue')}
          stretch
        >
          <ColumnLayout columns={draft.showWhen ? 4 : 1}>
            <Select
              ariaLabel={intl.formatMessage(messages.showLabel)}
              selectedOption={{
                value: draft.showWhen ? 'when' : 'always',
                label: intl.formatMessage(draft.showWhen ? messages.showWhen : messages.showAlways),
              }}
              options={[
                { value: 'always', label: intl.formatMessage(messages.showAlways) },
                { value: 'when', label: intl.formatMessage(messages.showWhen), disabled: sources.length === 0 },
              ]}
              onChange={({ detail }) => setCondition(detail.selectedOption.value === 'when' ? {} : null)}
            />
            {draft.showWhen && (
              <Select
                ariaLabel={intl.formatMessage(messages.sourceLabel)}
                selectedOption={source ? { value: source.uid, label: source.label || source.key } : null}
                options={sources.map((q) => ({ value: q.uid, label: q.label || q.key, description: q.key }))}
                onChange={({ detail }) => setCondition({ question: detail.selectedOption.value })}
              />
            )}
            {draft.showWhen && (
              <Select
                ariaLabel={intl.formatMessage(messages.operatorLabel)}
                selectedOption={{ value: draft.showWhen.operator, label: intl.formatMessage(operatorMessages[draft.showWhen.operator]) }}
                options={SHOW_WHEN_OPERATORS.map((o) => ({ value: o, label: intl.formatMessage(operatorMessages[o]) }))}
                onChange={({ detail }) => setCondition({ operator: detail.selectedOption.value as ShowWhenOperator })}
              />
            )}
            {draft.showWhen &&
              (draft.showWhen.operator === 'is_one_of' ? (
                <Multiselect
                  ariaLabel={intl.formatMessage(messages.valueLabel)}
                  placeholder={intl.formatMessage(messages.valuePlaceholder)}
                  selectedOptions={selectedValues as MultiselectProps.Option[]}
                  options={valueOptions}
                  onChange={({ detail }) => setCondition({ values: detail.selectedOptions.map((o) => fromOptionValue(o.value)) })}
                />
              ) : (
                <Select
                  ariaLabel={intl.formatMessage(messages.valueLabel)}
                  placeholder={intl.formatMessage(messages.valuePlaceholder)}
                  selectedOption={selectedValues[0] ?? null}
                  options={valueOptions}
                  onChange={({ detail }) => setCondition({ values: [fromOptionValue(detail.selectedOption.value)] })}
                />
              ))}
          </ColumnLayout>
        </FormField>
      </SpaceBetween>
    </Container>
  );
};

export default QuestionForm;
