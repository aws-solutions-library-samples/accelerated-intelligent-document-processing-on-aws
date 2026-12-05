// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Questionnaire panel of a review item. What has to hold: each type gets its
 * labelled control and an answer reaches `onAnswer` as the value the service expects; a
 * question its Show when hides is not shown; a required question says so in words, and
 * a missing answer is an error message under it once errors are shown; read-only, every
 * label and answer is plain text, so an answer holding HTML or Markdown renders as the
 * characters typed and never as markup.
 */

import React, { useState } from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

import QuestionnairePanel from '../QuestionnairePanel';
import { withHiddenCleared, type AnswerValue, type Answers, type Question, type Questionnaire } from '../questionnaire';

const q = (over: Partial<Question> & Pick<Question, 'key' | 'type' | 'label'>): Question => ({
  required: false,
  help: '',
  choices: [],
  multiline: false,
  max_length: null,
  minimum: null,
  maximum: null,
  show_when: null,
  ...over,
});

const QUESTIONNAIRE: Questionnaire = {
  id: 'customer-changes',
  version: 3,
  questions: [
    q({ key: 'approve_change', label: 'Approve this name change?', type: 'yes_no', required: true }),
    q({
      key: 'decline_reason',
      label: 'Why not?',
      type: 'choice',
      required: true,
      help: "Pick the main reason. It's sent to the customer team.",
      choices: [
        { key: 'name_mismatch', label: "Name doesn't match the account" },
        { key: 'other', label: 'Other' },
      ],
      show_when: { question: 'approve_change', operator: 'is', values: [false] },
    }),
    q({
      key: 'checks',
      label: 'Checks performed',
      type: 'multi_choice',
      choices: [
        { key: 'photo', label: 'Photo and text aligned' },
        { key: 'mrz', label: 'Machine-readable zone matches' },
      ],
    }),
    q({ key: 'customer_note', label: 'Note for the customer', type: 'text', multiline: true, max_length: 1000 }),
    q({ key: 'amount', label: 'Amount', type: 'number', minimum: 0, maximum: 5000 }),
  ],
};

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const fieldNamed = (label: string) =>
  createWrapper(document.body)
    .findAllFormFields()
    .find((f) => f.findLabel()?.getElement().textContent?.startsWith(label));

/** The panel with its answers held as the page holds them: a hidden question's answer cleared at once. */
const Answering = ({ onAnswer, initial = {} }: { onAnswer: (key: string, value: AnswerValue) => void; initial?: Answers }) => {
  const [answers, setAnswers] = useState<Answers>(initial);
  return (
    <QuestionnairePanel
      questionnaire={QUESTIONNAIRE}
      answers={answers}
      onAnswer={(key, value) => {
        onAnswer(key, value);
        setAnswers((a) => withHiddenCleared(QUESTIONNAIRE, { ...a, [key]: value }));
      }}
    />
  );
};

describe('answering', () => {
  it('shows Why not? only while the change is not approved, and sends each type its value', () => {
    const onAnswer = vi.fn();
    render(<Answering onAnswer={onAnswer} />, { wrapper: English });
    expect(fieldNamed('Why not?')).toBeUndefined();

    const yesNo = fieldNamed('Approve this name change?')!.findControl()!.findRadioGroup()!;
    // Two labelled options, operable by keyboard as a radio group.
    expect(yesNo.findButtons().map((b) => b.findLabel().getElement().textContent)).toEqual(['Yes', 'No']);
    yesNo.findInputByValue('false')!.click();
    expect(onAnswer).toHaveBeenLastCalledWith('approve_change', false);
    const why = fieldNamed('Why not?')!;
    expect(why.findDescription()!.getElement().textContent).toBe("Pick the main reason. It's sent to the customer team.");
    why.findControl()!.findSelect()!.openDropdown();
    why.findControl()!.findSelect()!.selectOptionByValue('other');
    expect(onAnswer).toHaveBeenLastCalledWith('decline_reason', 'other');

    yesNo.findInputByValue('true')!.click();
    expect(fieldNamed('Why not?')).toBeUndefined();

    // Multiple choice keeps the questionnaire's order, whatever order the boxes are ticked in.
    const boxes = createWrapper(fieldNamed('Checks performed')!.getElement()).findAllCheckboxes();
    fireEvent.click(boxes[1].findNativeInput().getElement());
    fireEvent.click(boxes[0].findNativeInput().getElement());
    expect(onAnswer).toHaveBeenLastCalledWith('checks', ['photo', 'mrz']);

    fieldNamed('Amount')!.findControl()!.findInput()!.setInputValue('12.5');
    expect(onAnswer).toHaveBeenLastCalledWith('amount', 12.5);
    expect(fieldNamed('Amount')!.findConstraint()!.getElement().textContent).toBe('From 0 to 5,000.');

    fieldNamed('Note for the customer')!.findControl()!.findTextarea()!.setTextareaValue('Rivera-Chan');
    expect(onAnswer).toHaveBeenLastCalledWith('customer_note', 'Rivera-Chan');
    expect(fieldNamed('Note for the customer')!.findConstraint()!.getElement().textContent).toBe('11 / 1,000 characters');
  });

  it('says a question is required in words, and names a missing answer once errors are shown', () => {
    render(<QuestionnairePanel questionnaire={QUESTIONNAIRE} answers={{ approve_change: false }} onAnswer={vi.fn()} showErrors />, {
      wrapper: English,
    });
    const why = fieldNamed('Why not?')!;
    expect(why.findLabel()!.getElement().textContent).toBe('Why not? (required)');
    expect(why.findError()!.getElement().textContent).toBe('Answer this question.');
    // An answered required question has no error.
    expect(fieldNamed('Approve this name change?')!.findError()).toBeNull();
    // An optional one has neither.
    expect(fieldNamed('Amount')!.findLabel()!.getElement().textContent).toBe('Amount');
  });
});

describe('a number box', () => {
  it('answers nothing, and says so, for text that is not a number', () => {
    const onAnswer = vi.fn();
    render(<Answering onAnswer={onAnswer} initial={{ amount: 12 }} />, { wrapper: English });
    fieldNamed('Amount')!.findControl()!.findInput()!.setInputValue('-');
    expect(onAnswer).toHaveBeenLastCalledWith('amount', null);
    expect(fieldNamed('Amount')!.findError()!.getElement().textContent).toBe('Enter a number.');
  });

  it('clears that error when a reload replaces the answer with a number', () => {
    const { rerender } = render(<QuestionnairePanel questionnaire={QUESTIONNAIRE} answers={{ amount: 12 }} onAnswer={vi.fn()} />, {
      wrapper: English,
    });
    fieldNamed('Amount')!.findControl()!.findInput()!.setInputValue('-');
    expect(fieldNamed('Amount')!.findError()).not.toBeNull();
    rerender(<QuestionnairePanel questionnaire={QUESTIONNAIRE} answers={{ amount: 40 }} onAnswer={vi.fn()} />);
    expect(fieldNamed('Amount')!.findControl()!.findInput()!.getInputValue()).toBe('40');
    expect(fieldNamed('Amount')!.findError()).toBeNull();
  });
});

describe('while an action runs', () => {
  it('shows the controls disabled', () => {
    render(<QuestionnairePanel questionnaire={QUESTIONNAIRE} answers={{}} onAnswer={vi.fn()} disabled />, { wrapper: English });
    expect(fieldNamed('Note for the customer')!.findControl()!.findTextarea()!.findNativeTextarea().getElement().disabled).toBe(true);
    expect(fieldNamed('Amount')!.findControl()!.findInput()!.isDisabled()).toBe(true);
  });
});

describe('read-only', () => {
  it('shows labels and answers as plain text, never as markup', () => {
    const hostile: Questionnaire = {
      id: 'x',
      version: 1,
      questions: [
        q({ key: 'note', label: 'Note <b>bold</b>', type: 'text', help: '<img src=x onerror="alert(1)">' }),
        q({ key: 'pick', label: 'Pick', type: 'choice', choices: [{ key: 'a', label: '<script>alert(2)</script>' }] }),
      ],
    };
    const answer = '<img src=x onerror="alert(3)"> **not bold** [link](javascript:alert(4))\nsecond line';
    const { container } = render(<QuestionnairePanel questionnaire={hostile} answers={{ note: answer, pick: 'a' }} />, {
      wrapper: English,
    });

    expect(container.querySelector('img, b, script, a, strong')).toBeNull();
    expect(screen.getByText('Note <b>bold</b>')).toBeTruthy();
    expect(container.textContent).toContain(answer);
    expect(container.textContent).toContain('<script>alert(2)</script>');
    // Read-only shows no control to change an answer.
    expect(createWrapper(container).findAllInputs()).toHaveLength(0);
    expect(createWrapper(container).findAllTextareas()).toHaveLength(0);
  });

  it('says No answer for a question left unanswered', () => {
    render(<QuestionnairePanel questionnaire={QUESTIONNAIRE} answers={{ approve_change: true }} />, { wrapper: English });
    expect(fieldNamed('Approve this name change?')!.findControl()!.getElement().textContent).toBe('Yes');
    expect(fieldNamed('Amount')!.findControl()!.getElement().textContent).toBe('No answer');
  });
});
