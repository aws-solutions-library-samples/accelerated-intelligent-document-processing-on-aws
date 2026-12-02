// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The questionnaire rules the screen applies before the service does. What has to hold:
 * a key is generated from a label as the service generates it (questionnaire.py
 * key_from_label), unique among the keys taken; Show when hides a question, and a chain
 * of conditions hides everything below a hidden question, and hidden answers are
 * cleared; the required questions left unanswered are the visible ones; the finishing
 * button reads Submit exactly when the item has questions or its extracted data isn't
 * Edit; and an ANSWERS_INVALID refusal is read back into its keys and reasons.
 */

import { describe, expect, it } from 'vitest';

import {
  finishesWithSubmit,
  keyFromLabel,
  parseQuestionnaire,
  refusedAnswers,
  unansweredRequired,
  visibleKeys,
  withHiddenCleared,
  type Question,
  type Questionnaire,
} from '../questionnaire';

const q = (over: Partial<Question> & Pick<Question, 'key' | 'type'>): Question => ({
  label: over.key,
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

/** The issue's example: Why not? and the note only when the change is not approved. */
const APPROVAL: Questionnaire = {
  id: 'customer-changes',
  version: 3,
  questions: [
    q({ key: 'approve_change', label: 'Approve this name change?', type: 'yes_no', required: true }),
    q({
      key: 'decline_reason',
      label: 'Why not?',
      type: 'choice',
      required: true,
      choices: [
        { key: 'name_mismatch', label: "Name doesn't match the account" },
        { key: 'other', label: 'Other' },
      ],
      show_when: { question: 'approve_change', operator: 'is', values: [false] },
    }),
    q({
      key: 'other_detail',
      label: 'Say more',
      type: 'text',
      required: true,
      show_when: { question: 'decline_reason', operator: 'is', values: ['other'] },
    }),
    q({ key: 'evidence_ref', label: 'Evidence reference', type: 'text' }),
  ],
};

describe('a key generated from a label', () => {
  it.each([
    ['Approve this name change?', [], 'approve_this_name_change'],
    ['  Why not?  ', [], 'why_not'],
    ['2nd reviewer', [], 'q_2nd_reviewer'],
    ['???', [], 'q'],
    ['Why not?', ['why_not'], 'why_not_2'],
    ['Why not?', ['why_not', 'why_not_2'], 'why_not_3'],
    ['Ça va, Zoë?', [], 'a_va_zo'],
    ['x'.repeat(60), [], 'x'.repeat(40)],
    ['x'.repeat(60), ['x'.repeat(40)], `${'x'.repeat(38)}_2`],
  ])('%j (taken %j) is %j', (label, taken, key) => {
    expect(keyFromLabel(label, taken)).toBe(key);
    expect(key).toMatch(/^[a-z][a-z0-9_]{0,39}$/);
  });
});

describe('Show when', () => {
  it('shows a question only while the answer it reads holds, and hides a chain below a hidden question', () => {
    expect([...visibleKeys(APPROVAL, {})]).toEqual(['approve_change', 'evidence_ref']);
    expect([...visibleKeys(APPROVAL, { approve_change: false })]).toEqual(['approve_change', 'decline_reason', 'evidence_ref']);
    expect([...visibleKeys(APPROVAL, { approve_change: false, decline_reason: 'other' })]).toEqual([
      'approve_change',
      'decline_reason',
      'other_detail',
      'evidence_ref',
    ]);
    // Approving hides Why not?, and with it the question that depends on Why not?'s answer.
    expect([...visibleKeys(APPROVAL, { approve_change: true, decline_reason: 'other' })]).toEqual(['approve_change', 'evidence_ref']);
  });

  it('clears the answers of the questions it hides', () => {
    expect(
      withHiddenCleared(APPROVAL, { approve_change: true, decline_reason: 'other', other_detail: 'typed before', evidence_ref: 'E-1' }),
    ).toEqual({ approve_change: true, decline_reason: null, other_detail: null, evidence_ref: 'E-1' });
  });

  it('is not, like is, waits for an answer', () => {
    const quest: Questionnaire = {
      id: 'x',
      version: 1,
      questions: [
        q({ key: 'a', type: 'yes_no' }),
        q({ key: 'b', type: 'text', show_when: { question: 'a', operator: 'is_not', values: [true] } }),
      ],
    };
    expect(visibleKeys(quest, {}).has('b')).toBe(false);
    expect(visibleKeys(quest, { a: false }).has('b')).toBe(true);
    expect(visibleKeys(quest, { a: true }).has('b')).toBe(false);
  });
});

describe('required questions left unanswered', () => {
  it('names only the visible ones, and counts blank text and an empty list as unanswered', () => {
    expect(unansweredRequired(APPROVAL, {}).map((x) => x.label)).toEqual(['Approve this name change?']);
    expect(unansweredRequired(APPROVAL, { approve_change: false }).map((x) => x.label)).toEqual(['Why not?']);
    expect(unansweredRequired(APPROVAL, { approve_change: false, decline_reason: 'other', other_detail: '   ' }).map((x) => x.key)).toEqual(
      ['other_detail'],
    );
    expect(unansweredRequired(APPROVAL, { approve_change: true })).toEqual([]);
  });
});

describe('the finishing button', () => {
  it.each([
    [APPROVAL, 'edit', true],
    [APPROVAL, 'view_only', true],
    [null, 'view_only', true],
    [null, 'hidden', true],
    [null, 'edit', false],
    // A questionnaire saved with no questions asks nothing.
    [{ id: 'x', version: 2, questions: [] }, 'edit', false],
  ] as const)('with questionnaire %#, extracted data %s, reads Submit: %s', (questionnaire, mode, submit) => {
    expect(finishesWithSubmit(questionnaire as Questionnaire | null, mode)).toBe(submit);
  });
});

describe('reading what the API sends', () => {
  it('parses a questionnaire from its JSON text, keeping only what it knows', () => {
    const parsed = parseQuestionnaire(
      JSON.stringify({
        id: 'q',
        version: 2,
        questions: [
          { key: 'a', label: 'A?', type: 'yes_no', future_setting: 1 },
          { key: 'b', type: 'nope' },
        ],
      }),
    );
    expect(parsed?.version).toBe(2);
    expect(parsed?.questions.map((x) => x.key)).toEqual(['a']);
    expect(parseQuestionnaire(null)).toBeNull();
    expect(parseQuestionnaire('not json')).toBeNull();
  });

  it('reads the questions an ANSWERS_INVALID refusal names, with their reasons', () => {
    expect(refusedAnswers('ANSWERS_INVALID: the answers are not valid: decline_reason (required), amount (above its maximum)')).toEqual([
      { key: 'decline_reason', reason: 'required' },
      { key: 'amount', reason: 'above its maximum' },
    ]);
    expect(refusedAnswers('STALE_ANSWERS: newer answers were saved')).toEqual([]);
    // A reason may hold parentheses of its own.
    expect(refusedAnswers('ANSWERS_INVALID: the answers are not valid: due (not a date (YYYY-MM-DD)), amount (required)')).toEqual([
      { key: 'due', reason: 'not a date (YYYY-MM-DD)' },
      { key: 'amount', reason: 'required' },
    ]);
    // A final period or line break, and a name the service could not match to a question.
    expect(
      refusedAnswers('ANSWERS_INVALID: the answers are not valid: Old-Key (not a question of this questionnaire), amount (required).\n'),
    ).toEqual([
      { key: 'Old-Key', reason: 'not a question of this questionnaire' },
      { key: 'amount', reason: 'required' },
    ]);
  });
});
