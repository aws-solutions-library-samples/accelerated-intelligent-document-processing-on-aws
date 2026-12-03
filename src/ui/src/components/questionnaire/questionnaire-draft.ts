// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A questionnaire as an Admin edits it in a queue's settings, and the API input it saves
// as. A question's key is generated from its label until the Admin edits it, and is
// fixed once the question has been saved in a version (`locked`): downstream code reads
// answers by it. A saved question also keeps its type, and a saved choice its key, as
// the service requires. Show when conditions refer to questions and choices by a draft
// id rather than by key, so editing an unsaved key keeps them pointing at the same
// question. `draftProblems` holds the checks the service would refuse, as codes the
// editor words, so the Admin sees them before saving; the service checks again.
import {
  CONDITION_SOURCE_TYPES,
  KEY_PATTERN,
  MAX_CHOICES,
  MAX_HELP_LENGTH,
  MAX_LABEL_LENGTH,
  MAX_QUESTIONS,
  MAX_TEXT_LENGTH,
  keyFromLabel,
  type QuestionType,
  type Questionnaire,
  type ShowWhenOperator,
} from './questionnaire';

export interface DraftChoice {
  uid: string;
  key: string;
  label: string;
  /** The Admin edited the key, so it no longer follows the label. */
  keyEdited: boolean;
  /** Saved in a version: the key can't change. */
  locked: boolean;
}

export interface DraftCondition {
  /** The uid of the earlier question it reads. */
  question: string;
  operator: ShowWhenOperator;
  /** `true`/`false` for a yes/no question; choice uids for a choice question. */
  values: (boolean | string)[];
}

export interface DraftQuestion {
  uid: string;
  key: string;
  keyEdited: boolean;
  /** Saved in a version: the key and the type can't change. */
  locked: boolean;
  /** One of the queue's checklist items, which the first save turns into a question whatever the draft says. */
  fromChecklist: boolean;
  label: string;
  type: QuestionType;
  required: boolean;
  help: string;
  choices: DraftChoice[];
  multiline: boolean;
  /** Typed text: a whole number, or empty for the service's limit. */
  maxLength: string;
  minimum: string;
  maximum: string;
  showWhen: DraftCondition | null;
}

let nextUid = 0;
const uid = (): string => {
  nextUid += 1;
  return `d${nextUid}`;
};

const numberText = (n: number | null | undefined): string => (n == null ? '' : String(n));

/**
 * The questions to edit: the queue's current version, or, for a queue that has never
 * had one, its checklist items as optional yes/no questions `check_1`, `check_2`, …, as
 * the first save makes them.
 */
export const draftFromQuestionnaire = (questionnaire: Questionnaire | null, checklist: readonly string[] = []): DraftQuestion[] => {
  if (!questionnaire) {
    return checklist
      .filter((item) => item.trim())
      .map((item, i) => ({
        ...blankQuestion([]),
        key: `check_${i + 1}`,
        keyEdited: true,
        // The first save adds check_<n> for every checklist item it does not find, so the key stays.
        locked: true,
        fromChecklist: true,
        label: item.slice(0, MAX_LABEL_LENGTH),
      }));
  }
  const uids = new Map<string, string>();
  const choiceUids = new Map<string, Map<string, string>>();
  const drafts = questionnaire.questions.map((q): DraftQuestion => {
    const id = uid();
    uids.set(q.key, id);
    const choices = q.choices.map((c) => ({ uid: uid(), key: c.key, label: c.label, keyEdited: true, locked: true }));
    choiceUids.set(q.key, new Map(choices.map((c) => [c.key, c.uid])));
    return {
      uid: id,
      key: q.key,
      keyEdited: true,
      locked: true,
      fromChecklist: false,
      label: q.label,
      type: q.type,
      required: q.required,
      help: q.help,
      choices,
      multiline: q.multiline,
      maxLength: numberText(q.max_length),
      minimum: numberText(q.minimum),
      maximum: numberText(q.maximum),
      showWhen: null,
    };
  });
  questionnaire.questions.forEach((q, i) => {
    const condition = q.show_when;
    const source = condition ? uids.get(condition.question) : undefined;
    if (!condition || !source) return;
    const choices = choiceUids.get(condition.question);
    drafts[i].showWhen = {
      question: source,
      operator: condition.operator,
      values: condition.values.map((v) => (typeof v === 'string' ? (choices?.get(v) ?? v) : v)),
    };
  });
  return drafts;
};

/** A new question with a label-generated key. */
export const blankQuestion = (takenKeys: readonly string[], label = ''): DraftQuestion => ({
  uid: uid(),
  key: label ? keyFromLabel(label, takenKeys) : '',
  keyEdited: false,
  locked: false,
  fromChecklist: false,
  label,
  type: 'yes_no',
  required: false,
  help: '',
  choices: [],
  multiline: false,
  maxLength: '',
  minimum: '',
  maximum: '',
  showWhen: null,
});

export const blankChoice = (takenKeys: readonly string[], label = ''): DraftChoice => ({
  uid: uid(),
  key: label ? keyFromLabel(label, takenKeys) : '',
  keyEdited: false,
  locked: false,
  label,
});

/** A question's label changed: its key follows, while the key is neither edited nor saved. */
export const withLabel = (question: DraftQuestion, label: string, takenKeys: readonly string[]): DraftQuestion => ({
  ...question,
  label,
  key: question.locked || question.keyEdited ? question.key : label.trim() ? keyFromLabel(label, takenKeys) : '',
});

/** A choice's label changed: its key follows, while the key is neither edited nor saved. */
export const choiceWithLabel = (choice: DraftChoice, label: string, takenKeys: readonly string[]): DraftChoice => ({
  ...choice,
  label,
  key: choice.locked || choice.keyEdited ? choice.key : label.trim() ? keyFromLabel(label, takenKeys) : '',
});

const isChoiceType = (type: QuestionType): boolean => type === 'choice' || type === 'multi_choice';

const parseNumber = (text: string): number | null => {
  if (!text.trim()) return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
};

/** The API's questionnaire input, `{questions: [...]}` in snake_case, holding only the settings each type has. */
export const toQuestionnaireInput = (drafts: readonly DraftQuestion[]): { questions: Record<string, unknown>[] } => {
  const byUid = new Map(drafts.map((d) => [d.uid, d]));
  return {
    questions: drafts.map((d) => {
      const out: Record<string, unknown> = {
        key: d.key,
        label: d.label.trim(),
        type: d.type,
        required: d.required,
        help: d.help.trim(),
      };
      if (isChoiceType(d.type)) out.choices = d.choices.map((c) => ({ key: c.key, label: c.label.trim() }));
      if (d.type === 'text') {
        out.multiline = d.multiline;
        const max = parseNumber(d.maxLength);
        if (max != null) out.max_length = max;
      }
      if (d.type === 'number') {
        const min = parseNumber(d.minimum);
        const max = parseNumber(d.maximum);
        if (min != null) out.minimum = min;
        if (max != null) out.maximum = max;
      }
      const source = d.showWhen ? byUid.get(d.showWhen.question) : undefined;
      if (d.showWhen && source) {
        out.show_when = {
          question: source.key,
          operator: d.showWhen.operator,
          values: d.showWhen.values.map((v) => (typeof v === 'string' ? (source.choices.find((c) => c.uid === v)?.key ?? v) : v)),
        };
      }
      return out;
    }),
  };
};

/** What would make the service refuse a question. */
export type DraftProblem =
  | 'labelRequired'
  | 'labelTooLong'
  | 'keyRule'
  | 'keyTaken'
  | 'helpTooLong'
  | 'choicesRequired'
  | 'tooManyChoices'
  | 'choiceLabelRequired'
  | 'choiceLabelTooLong'
  | 'choiceKeyRule'
  | 'choiceKeyTaken'
  | 'maxLengthRange'
  | 'minimumNumber'
  | 'maximumNumber'
  | 'rangeOrder'
  | 'showWhenEarlier'
  | 'showWhenValue';

/** The problems of each question, by uid; a question with none is left out. */
export const draftProblems = (drafts: readonly DraftQuestion[]): Record<string, DraftProblem[]> => {
  const out: Record<string, DraftProblem[]> = {};
  const keyCount = new Map<string, number>();
  for (const d of drafts) keyCount.set(d.key, (keyCount.get(d.key) ?? 0) + 1);
  drafts.forEach((d, index) => {
    const problems: DraftProblem[] = [];
    if (!d.label.trim()) problems.push('labelRequired');
    if (d.label.trim().length > MAX_LABEL_LENGTH) problems.push('labelTooLong');
    if (!KEY_PATTERN.test(d.key)) problems.push('keyRule');
    else if ((keyCount.get(d.key) ?? 0) > 1) problems.push('keyTaken');
    if (d.help.trim().length > MAX_HELP_LENGTH) problems.push('helpTooLong');
    if (isChoiceType(d.type)) {
      if (d.choices.length === 0) problems.push('choicesRequired');
      if (d.choices.length > MAX_CHOICES) problems.push('tooManyChoices');
      if (d.choices.some((c) => !c.label.trim())) problems.push('choiceLabelRequired');
      if (d.choices.some((c) => c.label.trim().length > MAX_LABEL_LENGTH)) problems.push('choiceLabelTooLong');
      const choiceKeys = d.choices.map((c) => c.key);
      if (choiceKeys.some((k) => !KEY_PATTERN.test(k))) problems.push('choiceKeyRule');
      else if (new Set(choiceKeys).size !== choiceKeys.length) problems.push('choiceKeyTaken');
    }
    if (d.type === 'text' && d.maxLength.trim()) {
      const max = Number(d.maxLength);
      if (!Number.isInteger(max) || max < 1 || max > MAX_TEXT_LENGTH) problems.push('maxLengthRange');
    }
    if (d.type === 'number') {
      const min = d.minimum.trim() ? Number(d.minimum) : null;
      const max = d.maximum.trim() ? Number(d.maximum) : null;
      if (min != null && !Number.isFinite(min)) problems.push('minimumNumber');
      if (max != null && !Number.isFinite(max)) problems.push('maximumNumber');
      if (min != null && max != null && Number.isFinite(min) && Number.isFinite(max) && min > max) problems.push('rangeOrder');
    }
    if (d.showWhen) {
      const sourceIndex = drafts.findIndex((s) => s.uid === d.showWhen?.question);
      const source = sourceIndex >= 0 ? drafts[sourceIndex] : undefined;
      if (!source || sourceIndex >= index || !CONDITION_SOURCE_TYPES.includes(source.type)) problems.push('showWhenEarlier');
      else {
        const { operator, values } = d.showWhen;
        const valid =
          values.length > 0 &&
          (operator === 'is_one_of' || values.length === 1) &&
          values.every((v) => (source.type === 'yes_no' ? typeof v === 'boolean' : source.choices.some((c) => c.uid === v)));
        if (!valid) problems.push('showWhenValue');
      }
    }
    if (problems.length) out[d.uid] = problems;
  });
  return out;
};

/** Whether there are more questions than a queue may have. */
export const tooManyQuestions = (drafts: readonly DraftQuestion[]): boolean => drafts.length > MAX_QUESTIONS;

/** The questions an earlier question's Show when may read: earlier yes/no and choice questions. */
export const conditionSources = (drafts: readonly DraftQuestion[], uidOf: string): DraftQuestion[] => {
  const index = drafts.findIndex((d) => d.uid === uidOf);
  const before = index < 0 ? drafts : drafts.slice(0, index);
  return before.filter((d) => CONDITION_SOURCE_TYPES.includes(d.type));
};

/** The questionnaire as saved, comparable: two drafts that save the same questions compare equal. */
export const draftSignature = (drafts: readonly DraftQuestion[]): string => JSON.stringify(toQuestionnaireInput(drafts));

/** A question moved up (-1) or down (+1). */
export const moved = (drafts: readonly DraftQuestion[], uidOf: string, by: -1 | 1): DraftQuestion[] => {
  const i = drafts.findIndex((d) => d.uid === uidOf);
  const j = i + by;
  if (i < 0 || j < 0 || j >= drafts.length) return [...drafts];
  const next = [...drafts];
  [next[i], next[j]] = [next[j], next[i]];
  return next;
};

/** The question keys in use, apart from one question's own. */
export const otherKeys = (drafts: readonly DraftQuestion[], uidOf: string): string[] =>
  drafts.filter((d) => d.uid !== uidOf).map((d) => d.key);
