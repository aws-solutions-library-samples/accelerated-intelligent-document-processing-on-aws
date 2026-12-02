// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The Questionnaire panel of a production review item: the questions of the version the
// item was queued with, one control per type, with the questions a Show when condition
// hides left out. Yes / No is a pair of labelled radio buttons, Choice a list, Multiple
// choice a group of checkboxes, Text a box (with a character count), Number a number box
// (with its range), Date a date picker. Without `onAnswer` the panel is read-only and
// shows each answer as text. A required question says so in words, and a missing or
// refused answer is an error message under its question, so neither relies on colour.
// Labels, help text and answers are user input and are rendered as plain text only.
import React, { useEffect, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import {
  Box,
  Button,
  Checkbox,
  Container,
  DatePicker,
  FormField,
  Header,
  Input,
  RadioGroup,
  Select,
  SpaceBetween,
  StatusIndicator,
  Textarea,
} from '@cloudscape-design/components';

import { useFormatters } from '../../i18n/format';
import {
  MAX_TEXT_LENGTH,
  answerProblem,
  isUnanswered,
  visibleKeys,
  type AnswerProblem,
  type AnswerValue,
  type Answers,
  type Question,
  type Questionnaire,
} from './questionnaire';
import { yesNoMessages } from './answer-messages';

export type PanelSaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'failed';

const messages = defineMessages<{
  header: NoMessageValues;
  version: { readonly version: number };
  required: NoMessageValues;
  saving: NoMessageValues;
  saved: NoMessageValues;
  pending: NoMessageValues;
  failed: NoMessageValues;
  answerRequired: NoMessageValues;
  refused: { readonly reason: string };
  noAnswer: NoMessageValues;
  characters: { readonly count: number; readonly max: number };
  range: { readonly min: string; readonly max: string };
  atLeast: { readonly min: string };
  atMost: { readonly max: string };
  choose: NoMessageValues;
  clear: { readonly label: string };
  openCalendar: NoMessageValues;
  openCalendarSelected: { readonly selectedDate: string };
  datePlaceholder: NoMessageValues;
}>({
  header: {
    id: 'questionnaire.panel.header',
    defaultMessage: 'Questionnaire',
    description: "Heading of the panel of a review item's edit page that holds the questions the reviewer answers.",
  },
  version: {
    id: 'questionnaire.panel.version',
    defaultMessage: 'Version {version, number}',
    description: 'Under the Questionnaire heading: the questionnaire version the item was queued with. {version} is its number.',
  },
  required: {
    id: 'questionnaire.panel.required',
    defaultMessage: '(required)',
    description: 'After the text of a question that must be answered before Submit, in the Questionnaire panel.',
  },
  saving: {
    id: 'questionnaire.panel.saving',
    defaultMessage: 'Saving…',
    description: 'Status of the Questionnaire panel while its answers are being saved.',
  },
  saved: {
    id: 'questionnaire.panel.saved',
    defaultMessage: 'Saved as you go',
    description: 'Status of the Questionnaire panel once its answers are saved.',
  },
  pending: {
    id: 'questionnaire.panel.pending',
    defaultMessage: 'Not saved yet',
    description: 'Status of the Questionnaire panel when an answer has changed and its save is about to start.',
  },
  failed: {
    id: 'questionnaire.panel.failed',
    defaultMessage: 'Not saved',
    description: 'Status of the Questionnaire panel when its answers could not be saved. The reason is shown below.',
  },
  answerRequired: {
    id: 'questionnaire.panel.answerRequired',
    defaultMessage: 'Answer this question.',
    description: 'Error under a required question left unanswered when Submit was pressed.',
  },
  refused: {
    id: 'questionnaire.panel.refused',
    defaultMessage: 'Not accepted: {reason}',
    description: "Error under a question whose answer the server refused. {reason} is the server's reason, in English, shown as it is.",
  },
  noAnswer: {
    id: 'questionnaire.panel.noAnswer',
    defaultMessage: 'No answer',
    description: 'Shown in place of an answer in a read-only questionnaire when there is none.',
  },
  characters: {
    id: 'questionnaire.panel.characters',
    defaultMessage: '{count, number} / {max, number} characters',
    description: 'Under a text answer: how many characters it has and the most it may have.',
  },
  range: {
    id: 'questionnaire.panel.range',
    defaultMessage: 'From {min} to {max}.',
    description: 'Under a number question: the smallest and the largest answer allowed, as formatted numbers.',
  },
  atLeast: {
    id: 'questionnaire.panel.atLeast',
    defaultMessage: '{min} or more.',
    description: 'Under a number question: the smallest answer allowed.',
  },
  atMost: {
    id: 'questionnaire.panel.atMost',
    defaultMessage: '{max} or less.',
    description: 'Under a number question: the largest answer allowed.',
  },
  choose: {
    id: 'questionnaire.panel.choose',
    defaultMessage: 'Choose an answer',
    description: 'Placeholder of the list of a Choice question before an answer is chosen.',
  },
  clear: {
    id: 'questionnaire.panel.clear',
    defaultMessage: 'Clear the answer to {label}',
    description: 'Screen-reader name of the button that removes the answer of an optional question. {label} is the question.',
  },
  openCalendar: {
    id: 'questionnaire.panel.openCalendar',
    defaultMessage: 'Choose a date',
    description: 'Screen-reader name of the calendar button of a Date question.',
  },
  openCalendarSelected: {
    id: 'questionnaire.panel.openCalendarSelected',
    defaultMessage: 'Choose a date, selected date is {selectedDate}',
    description: 'Screen-reader name of the calendar button of a Date question with a date chosen. {selectedDate} is that date.',
  },
  datePlaceholder: {
    id: 'questionnaire.panel.datePlaceholder',
    defaultMessage: 'YYYY/MM/DD',
    description: 'Placeholder of the date box of a Date question: the order of year, month and day to type, as letters.',
  },
});

const problemMessages = defineMessages<Record<AnswerProblem, NoMessageValues>>({
  tooLong: {
    id: 'questionnaire.panel.problem.tooLong',
    defaultMessage: 'The answer is too long.',
    description: 'Error under a text answer longer than allowed.',
  },
  belowMinimum: {
    id: 'questionnaire.panel.problem.belowMinimum',
    defaultMessage: 'The number is below the minimum.',
    description: 'Error under a number answer smaller than allowed.',
  },
  aboveMaximum: {
    id: 'questionnaire.panel.problem.aboveMaximum',
    defaultMessage: 'The number is above the maximum.',
    description: 'Error under a number answer larger than allowed.',
  },
  notANumber: {
    id: 'questionnaire.panel.problem.notANumber',
    defaultMessage: 'Enter a number.',
    description: 'Error under a number answer that is not a number.',
  },
  notADate: {
    id: 'questionnaire.panel.problem.notADate',
    defaultMessage: 'Enter a date.',
    description: 'Error under a date answer that is not a date.',
  },
});

/** An answer as plain text: Yes or No, a choice's label, the labels of several, the text, the number or the date. */
export const AnswerText = ({ question, value }: { question?: Question; value: AnswerValue | undefined }): React.JSX.Element => {
  const intl = useIntl();
  const { formatNumber } = useFormatters();
  if (isUnanswered(value)) {
    return (
      <Box color="text-body-secondary">
        <FormattedMessage {...messages.noAnswer} />
      </Box>
    );
  }
  const labelOf = (key: string) => question?.choices.find((c) => c.key === key)?.label ?? key;
  let text: string;
  if (typeof value === 'boolean') text = intl.formatMessage(value ? yesNoMessages.yes : yesNoMessages.no);
  else if (Array.isArray(value)) text = value.map(labelOf).join(', ');
  else if (typeof value === 'number') text = formatNumber(value);
  else text = question?.type === 'choice' ? labelOf(value as string) : String(value);
  // Plain text: whatever the answer holds is shown as typed, never as markup.
  return (
    <Box variant="p">
      <span style={{ whiteSpace: 'pre-wrap' }}>{text}</span>
    </Box>
  );
};

/** A number box: the typed text is kept while it is not (yet) a number, and the answer is the number. */
const NumberAnswer = ({
  value,
  onChange,
  onTextInvalid,
  invalid,
  disabled,
}: {
  value: AnswerValue | undefined;
  onChange: (v: number | null) => void;
  /** The text typed is not a number: the answer is then empty. */
  onTextInvalid: (bad: boolean) => void;
  invalid: boolean;
  disabled: boolean;
}) => {
  const [text, setText] = useState(typeof value === 'number' ? String(value) : '');
  useEffect(() => {
    if (typeof value === 'number' && Number(text) !== value) {
      // Replaced from outside (a reload): the number shown is the answer, so no error is left.
      setText(String(value));
      onTextInvalid(false);
    }
    if (value == null && text.trim() && Number.isFinite(Number(text))) setText('');
  }, [value]);
  return (
    <Input
      // Text, not a number field: a browser's number field reports what it can't read as
      // empty, so "-" would silently clear the answer; read here, it is named instead.
      inputMode="decimal"
      value={text}
      invalid={invalid}
      disabled={disabled}
      onChange={({ detail }) => {
        setText(detail.value);
        const blank = !detail.value.trim();
        const n = Number(detail.value);
        const bad = !blank && !Number.isFinite(n);
        onTextInvalid(bad);
        // Text that is not a number answers nothing: the last number typed is not kept.
        onChange(blank || bad ? null : n);
      }}
    />
  );
};

interface QuestionnairePanelProps {
  questionnaire: Questionnaire;
  answers: Answers;
  /** Omitted: the panel is read-only. */
  onAnswer?: (key: string, value: AnswerValue) => void;
  /** Mark required questions left unanswered (after Submit was held). */
  showErrors?: boolean;
  /** The service's reasons for refused answers, by question key. */
  refused?: Record<string, string>;
  saveState?: PanelSaveState;
  /** Why the answers could not be saved, worded. */
  saveError?: string | null;
  /** Shown above the questions (a notice). */
  notice?: React.ReactNode;
  /** The controls are shown but can't be used: an action is running. */
  disabled?: boolean;
}

const QuestionnairePanel = ({
  questionnaire,
  answers,
  onAnswer,
  showErrors = false,
  refused = {},
  saveState = 'idle',
  saveError = null,
  notice,
  disabled = false,
}: QuestionnairePanelProps): React.JSX.Element => {
  const intl = useIntl();
  // Number questions whose box holds text that is not a number.
  const [badNumbers, setBadNumbers] = useState<ReadonlySet<string>>(new Set());
  const { formatNumber } = useFormatters();
  const visible = visibleKeys(questionnaire, answers);
  const editable = !!onAnswer;

  const status =
    !editable || saveState === 'idle' ? null : saveState === 'saving' ? (
      <StatusIndicator type="loading">
        <FormattedMessage {...messages.saving} />
      </StatusIndicator>
    ) : saveState === 'pending' ? (
      <StatusIndicator type="pending">
        <FormattedMessage {...messages.pending} />
      </StatusIndicator>
    ) : saveState === 'failed' ? (
      <StatusIndicator type="error">
        <FormattedMessage {...messages.failed} />
      </StatusIndicator>
    ) : (
      <StatusIndicator type="success">
        <FormattedMessage {...messages.saved} />
      </StatusIndicator>
    );

  const errorOf = (q: Question): string | undefined => {
    const value = answers[q.key];
    if (refused[q.key]) return intl.formatMessage(messages.refused, { reason: refused[q.key] });
    if (!editable) return undefined;
    if (badNumbers.has(q.key)) return intl.formatMessage(problemMessages.notANumber);
    const problem = answerProblem(q, value);
    if (problem) return intl.formatMessage(problemMessages[problem]);
    if (showErrors && q.required && isUnanswered(value)) return intl.formatMessage(messages.answerRequired);
    return undefined;
  };

  const constraintOf = (q: Question): string | undefined => {
    if (!editable) return undefined;
    if (q.type === 'text') {
      const count = typeof answers[q.key] === 'string' ? (answers[q.key] as string).length : 0;
      return intl.formatMessage(messages.characters, { count, max: q.max_length ?? MAX_TEXT_LENGTH });
    }
    if (q.type === 'number') {
      if (q.minimum != null && q.maximum != null)
        return intl.formatMessage(messages.range, { min: formatNumber(q.minimum), max: formatNumber(q.maximum) });
      if (q.minimum != null) return intl.formatMessage(messages.atLeast, { min: formatNumber(q.minimum) });
      if (q.maximum != null) return intl.formatMessage(messages.atMost, { max: formatNumber(q.maximum) });
    }
    return undefined;
  };

  const control = (q: Question): React.ReactNode => {
    const value = answers[q.key];
    const set = (v: AnswerValue) => onAnswer?.(q.key, v);
    const invalid = !!errorOf(q);
    switch (q.type) {
      case 'yes_no':
        return (
          <RadioGroup
            direction="horizontal"
            value={typeof value === 'boolean' ? String(value) : null}
            readOnly={disabled}
            onChange={({ detail }) => set(detail.value === 'true')}
            items={[
              { value: 'true', label: intl.formatMessage(yesNoMessages.yes) },
              { value: 'false', label: intl.formatMessage(yesNoMessages.no) },
            ]}
          />
        );
      case 'choice': {
        const options = q.choices.map((c) => ({ value: c.key, label: c.label }));
        return (
          <Select
            selectedOption={options.find((o) => o.value === value) ?? null}
            options={options}
            placeholder={intl.formatMessage(messages.choose)}
            invalid={invalid}
            disabled={disabled}
            onChange={({ detail }) => set(detail.selectedOption.value ?? null)}
          />
        );
      }
      case 'multi_choice': {
        const chosen = Array.isArray(value) ? value : [];
        const order = q.choices.map((c) => c.key);
        return (
          <SpaceBetween size="xxs">
            {q.choices.map((c) => (
              <Checkbox
                key={c.key}
                checked={chosen.includes(c.key)}
                disabled={disabled}
                onChange={({ detail }) => {
                  const next = detail.checked ? [...chosen, c.key] : chosen.filter((k) => k !== c.key);
                  set(order.filter((k) => next.includes(k)));
                }}
              >
                {c.label}
              </Checkbox>
            ))}
          </SpaceBetween>
        );
      }
      case 'text':
        return q.multiline ? (
          <Textarea
            value={typeof value === 'string' ? value : ''}
            rows={3}
            invalid={invalid}
            disabled={disabled}
            onChange={({ detail }) => set(detail.value)}
          />
        ) : (
          <Input
            value={typeof value === 'string' ? value : ''}
            invalid={invalid}
            disabled={disabled}
            onChange={({ detail }) => set(detail.value)}
          />
        );
      case 'number':
        return (
          <NumberAnswer
            value={value}
            invalid={invalid}
            disabled={disabled}
            onChange={set}
            onTextInvalid={(bad) =>
              setBadNumbers((was) => {
                if (was.has(q.key) === bad) return was;
                const next = new Set(was);
                if (bad) next.add(q.key);
                else next.delete(q.key);
                return next;
              })
            }
          />
        );
      case 'date':
        return (
          <DatePicker
            value={typeof value === 'string' ? value : ''}
            placeholder={intl.formatMessage(messages.datePlaceholder)}
            invalid={invalid}
            disabled={disabled}
            openCalendarAriaLabel={(selectedDate) =>
              selectedDate ? intl.formatMessage(messages.openCalendarSelected, { selectedDate }) : intl.formatMessage(messages.openCalendar)
            }
            onChange={({ detail }) => set(detail.value || null)}
          />
        );
      default:
        return null;
    }
  };

  // Yes / No and Choice can't be emptied through their control: an optional one offers Clear.
  const clearable = (q: Question) =>
    editable && !disabled && !q.required && (q.type === 'yes_no' || q.type === 'choice') && !isUnanswered(answers[q.key]);

  return (
    <Container
      header={
        <Header variant="h2" description={intl.formatMessage(messages.version, { version: questionnaire.version })} actions={status}>
          <FormattedMessage {...messages.header} />
        </Header>
      }
    >
      <SpaceBetween size="l">
        {notice}
        {editable && saveState === 'failed' && saveError && <Box color="text-status-error">{saveError}</Box>}
        {questionnaire.questions
          .filter((q) => visible.has(q.key))
          .map((q) => (
            <FormField
              key={q.key}
              label={
                <span>
                  {q.label}
                  {q.required && (
                    <>
                      {' '}
                      <Box variant="span" fontWeight="normal" color="text-body-secondary">
                        <FormattedMessage {...messages.required} />
                      </Box>
                    </>
                  )}
                </span>
              }
              description={q.help || undefined}
              constraintText={constraintOf(q)}
              errorText={errorOf(q)}
              secondaryControl={
                clearable(q) ? (
                  <Button
                    variant="icon"
                    iconName="close"
                    ariaLabel={intl.formatMessage(messages.clear, { label: q.label })}
                    onClick={() => onAnswer?.(q.key, null)}
                  />
                ) : undefined
              }
              stretch
            >
              {editable ? control(q) : <AnswerText question={q} value={answers[q.key]} />}
            </FormField>
          ))}
      </SpaceBetween>
    </Container>
  );
};

export default QuestionnairePanel;
