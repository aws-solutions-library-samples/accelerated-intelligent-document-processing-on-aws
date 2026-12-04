// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A questionnaire as an Admin edits it. What has to hold: a new question's key follows
 * its label until the Admin edits the key, and a saved question's key (and a saved
 * choice's key) never changes; a queue with a checklist and no questionnaire starts with
 * its items as optional yes/no questions check_1, check_2, ..., whose keys are fixed; a
 * saved questionnaire comes back out as exactly the input it was read from, Show when
 * conditions included, after an unsaved key the condition reads is renamed; and a
 * reorder that puts a condition's question after it is reported before saving.
 */

import { describe, expect, it } from 'vitest';

import { parseQuestionnaire } from '../questionnaire';
import {
  blankQuestion,
  choiceWithLabel,
  draftFromQuestionnaire,
  draftProblems,
  draftSignature,
  moved,
  toQuestionnaireInput,
  withLabel,
} from '../questionnaire-draft';

/** A saved version as the API sends it. */
const SAVED = {
  id: 'customer-changes',
  version: 3,
  questions: [
    { key: 'approve_change', label: 'Approve this name change?', type: 'yes_no', required: true, help: '' },
    {
      key: 'decline_reason',
      label: 'Why not?',
      type: 'choice',
      required: true,
      help: "Pick the main reason. It's sent to the customer team.",
      choices: [
        { key: 'name_mismatch', label: "Name doesn't match the account" },
        { key: 'unreadable', label: 'Certificate unreadable' },
      ],
      show_when: { question: 'approve_change', operator: 'is', values: [false] },
    },
    {
      key: 'customer_note',
      label: 'Note for the customer',
      type: 'text',
      required: false,
      help: '',
      multiline: true,
      max_length: 1000,
      show_when: { question: 'decline_reason', operator: 'is_one_of', values: ['name_mismatch', 'unreadable'] },
    },
    { key: 'amount', label: 'Amount', type: 'number', required: false, help: '', minimum: 0, maximum: 5000 },
    { key: 'evidence_ref', label: 'Evidence reference', type: 'date', required: false, help: '' },
  ],
};

describe('keys', () => {
  it("follow a new question's label until the key is edited", () => {
    let d = blankQuestion([]);
    d = withLabel(d, 'Approve this name change?', []);
    expect(d.key).toBe('approve_this_name_change');
    d = withLabel(d, 'Approve the change?', []);
    expect(d.key).toBe('approve_the_change');
    // A label another question already took a key from gets a numbered key.
    expect(withLabel(blankQuestion([]), 'Approve the change?', ['approve_the_change']).key).toBe('approve_the_change_2');
    d = { ...d, key: 'approve_change', keyEdited: true };
    expect(withLabel(d, 'Approve this?', []).key).toBe('approve_change');
  });

  it('never change once the question is saved, and neither do its choices', () => {
    const [approve, decline] = draftFromQuestionnaire(parseQuestionnaire(JSON.stringify(SAVED)));
    expect(approve.locked).toBe(true);
    expect(withLabel(approve, 'Something else entirely', []).key).toBe('approve_change');
    expect(decline.choices.every((c) => c.locked)).toBe(true);
    expect(choiceWithLabel(decline.choices[0], 'Wrong name', []).key).toBe('name_mismatch');
    // A choice added to a saved question is new: its key follows its label.
    expect(choiceWithLabel({ uid: 'c', key: '', label: '', keyEdited: false, locked: false }, 'Wrong name', []).key).toBe('wrong_name');
  });
});

describe('a queue with a checklist and no questionnaire', () => {
  it('starts with its items as optional yes/no questions check_1, check_2, ..., with fixed keys', () => {
    const drafts = draftFromQuestionnaire(null, ['Signature present', '  ', 'Dates match']);
    expect(drafts.map((d) => [d.key, d.label, d.type, d.required, d.locked, d.fromChecklist])).toEqual([
      ['check_1', 'Signature present', 'yes_no', false, true, true],
      ['check_2', 'Dates match', 'yes_no', false, true, true],
    ]);
    expect(toQuestionnaireInput(drafts).questions[0]).toEqual({
      key: 'check_1',
      label: 'Signature present',
      type: 'yes_no',
      required: false,
      help: '',
    });
  });

  it('and no checklist starts empty', () => {
    expect(draftFromQuestionnaire(null, [])).toEqual([]);
  });
});

describe('the API input', () => {
  it('is the questionnaire it was read from, setting for setting', () => {
    const drafts = draftFromQuestionnaire(parseQuestionnaire(JSON.stringify(SAVED)));
    const input = toQuestionnaireInput(drafts);
    expect(input.questions).toEqual(SAVED.questions);
    // Unchanged, it compares equal: the dialog does not send it.
    expect(draftSignature(draftFromQuestionnaire(parseQuestionnaire(JSON.stringify(SAVED))))).toBe(draftSignature(drafts));
  });

  it("carries a condition on an unsaved question's renamed key, and holds only each type's settings", () => {
    const a = { ...withLabel(blankQuestion([]), 'Approve?', []), type: 'yes_no' as const };
    const b = {
      ...withLabel(blankQuestion([a.key]), 'Why?', [a.key]),
      type: 'text' as const,
      multiline: true,
      maxLength: '300',
      minimum: '4',
      showWhen: { question: a.uid, operator: 'is' as const, values: [false] },
    };
    const renamed = { ...a, key: 'approve', keyEdited: true };
    expect(toQuestionnaireInput([renamed, b]).questions).toEqual([
      { key: 'approve', label: 'Approve?', type: 'yes_no', required: false, help: '' },
      {
        key: 'why',
        label: 'Why?',
        type: 'text',
        required: false,
        help: '',
        multiline: true,
        max_length: 300,
        show_when: { question: 'approve', operator: 'is', values: [false] },
      },
    ]);
  });
});

describe('problems found before saving', () => {
  it('reports a condition whose question no longer comes first', () => {
    const drafts = draftFromQuestionnaire(parseQuestionnaire(JSON.stringify(SAVED)));
    expect(draftProblems(drafts)).toEqual({});
    const swapped = moved(drafts, drafts[1].uid, -1);
    expect(draftProblems(swapped)).toEqual({ [drafts[1].uid]: ['showWhenEarlier'] });
  });

  it('reports a missing label, a bad or repeated key, a choice question with no choices and a reversed range', () => {
    const one = { ...blankQuestion([]), key: 'Bad Key' };
    const two = { ...withLabel(blankQuestion([]), 'Same', []), type: 'choice' as const };
    const three = { ...withLabel(blankQuestion([]), 'Same', []), type: 'number' as const, minimum: '5', maximum: '1' };
    expect(draftProblems([one, two, three])).toEqual({
      [one.uid]: ['labelRequired', 'keyRule'],
      [two.uid]: ['keyTaken', 'choicesRequired'],
      [three.uid]: ['keyTaken', 'rangeOrder'],
    });
  });
});
