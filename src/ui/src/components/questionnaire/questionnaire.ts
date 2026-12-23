// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// Queue questionnaires in the web UI: the shapes the API sends (snake_case JSON, as
// `idp_common.review_queues.questionnaire` defines them), and the rules the screen
// applies before the service does: which questions a Show when condition hides, which
// required questions are unanswered, and how a key is generated from a label. The
// service checks every answer again; these rules exist so the screen can say what is
// missing before Submit is sent. Answers and labels are user input: callers render them
// as plain text only.

export type QuestionType = 'yes_no' | 'choice' | 'multi_choice' | 'text' | 'number' | 'date';
export const QUESTION_TYPES: readonly QuestionType[] = ['yes_no', 'choice', 'multi_choice', 'text', 'number', 'date'];
/** The question types a Show when condition may read. */
export const CONDITION_SOURCE_TYPES: readonly QuestionType[] = ['yes_no', 'choice'];
export type ShowWhenOperator = 'is' | 'is_not' | 'is_one_of';
export const SHOW_WHEN_OPERATORS: readonly ShowWhenOperator[] = ['is', 'is_not', 'is_one_of'];

export type ExtractedDataMode = 'edit' | 'view_only' | 'hidden';
export const EXTRACTED_DATA_MODES: readonly ExtractedDataMode[] = ['edit', 'view_only', 'hidden'];
export type DocumentPagesMode = 'shown' | 'not_shown';
export const DOCUMENT_PAGES_MODES: readonly DocumentPagesMode[] = ['shown', 'not_shown'];

/** The service's limits (questionnaire.py). */
export const MAX_QUESTIONS = 20;
export const MAX_CHOICES = 20;
export const MAX_TEXT_LENGTH = 2000;
export const MAX_LABEL_LENGTH = 200;
export const MAX_HELP_LENGTH = 500;
export const MAX_KEY_LENGTH = 40;
/** A question or choice key. */
export const KEY_PATTERN = /^[a-z][a-z0-9_]{0,39}$/;

export interface Choice {
  key: string;
  label: string;
}

export interface ShowWhen {
  question: string;
  operator: ShowWhenOperator;
  values: (boolean | string)[];
}

export interface Question {
  key: string;
  label: string;
  type: QuestionType;
  required: boolean;
  help: string;
  choices: Choice[];
  multiline: boolean;
  max_length: number | null;
  minimum: number | null;
  maximum: number | null;
  show_when: ShowWhen | null;
}

export interface Questionnaire {
  id: string;
  version: number;
  questions: Question[];
}

export type AnswerValue = boolean | string | number | string[] | null;
export type Answers = Record<string, AnswerValue>;
/** The edited text of an item's editable draft parts, by draft name. */
export type Drafts = Record<string, string>;

/** One part of what an item showed: today, one document. */
export interface ResultContent {
  type: string;
  key?: string;
  version?: string | null;
  sections?: { id: string; data_version?: string | null }[];
  sections_truncated?: boolean;
}

/** A submitted item's result. */
export interface ReviewResult {
  queue: string;
  cycle_id: string;
  content: ResultContent[];
  questionnaire: { id: string; version: number } | null;
  outcome: string;
  submitted_by: { user?: string; kind?: string; via?: string } | null;
  submitted_at: string | null;
  answers: Answers;
  labels: Record<string, string | string[] | null>;
  /** The edits of the item's editable draft parts it recorded. */
  drafts: Drafts;
}

export interface ResultNote {
  at?: string;
  event?: string;
  actor?: string;
  note?: string;
}

/** An earlier item's result of the document's current processing, with the notes left on that item. */
export interface EarlierResult {
  result: ReviewResult;
  notes: ResultNote[];
}

const isRecord = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown): string => (typeof v === 'string' ? v : '');
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** An AWSJSON value: the API sends JSON text; a value that is already parsed is taken as it is. */
export const parseJsonValue = (raw: unknown): unknown => {
  if (typeof raw !== 'string') return raw ?? null;
  if (!raw) return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
};

const parseChoice = (raw: unknown): Choice | null => (isRecord(raw) && str(raw.key) ? { key: str(raw.key), label: str(raw.label) } : null);

const parseShowWhen = (raw: unknown): ShowWhen | null => {
  if (!isRecord(raw) || !str(raw.question)) return null;
  const operator = SHOW_WHEN_OPERATORS.find((o) => o === raw.operator);
  if (!operator || !Array.isArray(raw.values)) return null;
  return {
    question: str(raw.question),
    operator,
    values: raw.values.filter((v): v is boolean | string => typeof v === 'boolean' || typeof v === 'string'),
  };
};

const parseQuestion = (raw: unknown): Question | null => {
  if (!isRecord(raw) || !str(raw.key)) return null;
  const type = QUESTION_TYPES.find((t) => t === raw.type);
  if (!type) return null;
  return {
    key: str(raw.key),
    label: str(raw.label),
    type,
    required: raw.required === true,
    help: str(raw.help),
    choices: Array.isArray(raw.choices) ? raw.choices.map(parseChoice).filter((c): c is Choice => c !== null) : [],
    multiline: raw.multiline === true,
    max_length: num(raw.max_length),
    minimum: num(raw.minimum),
    maximum: num(raw.maximum),
    show_when: parseShowWhen(raw.show_when),
  };
};

/** A questionnaire version as the API sends it, or null (none, or not readable). */
export const parseQuestionnaire = (raw: unknown): Questionnaire | null => {
  const value = parseJsonValue(raw);
  if (!isRecord(value) || !Array.isArray(value.questions)) return null;
  return {
    id: str(value.id),
    version: num(value.version) ?? 0,
    questions: value.questions.map(parseQuestion).filter((q): q is Question => q !== null),
  };
};

const parseAnswerValue = (v: unknown): AnswerValue => {
  if (typeof v === 'boolean' || typeof v === 'string') return v;
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (Array.isArray(v)) return v.filter((x): x is string => typeof x === 'string');
  return null;
};

/** Answers by question key. */
export const parseAnswers = (raw: unknown): Answers => {
  const value = parseJsonValue(raw);
  if (!isRecord(value)) return {};
  return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, parseAnswerValue(v)]));
};

/** Draft text by draft name; anything that is not text is left out. */
export const parseDrafts = (raw: unknown): Drafts => {
  const value = parseJsonValue(raw);
  if (!isRecord(value)) return {};
  return Object.fromEntries(Object.entries(value).filter((e): e is [string, string] => typeof e[1] === 'string'));
};

/** A document part of a result's content, which names its document; a case item shows its own parts with the item. */
const isDocumentPart = (c: unknown): c is Record<string, unknown> => isRecord(c) && !!str(c.key);

const parseResultValue = (value: unknown): ReviewResult | null => {
  if (!isRecord(value)) return null;
  const questionnaire = isRecord(value.questionnaire)
    ? { id: str(value.questionnaire.id), version: num(value.questionnaire.version) ?? 0 }
    : null;
  const labels: Record<string, string | string[] | null> = {};
  if (isRecord(value.labels)) {
    for (const [k, v] of Object.entries(value.labels)) {
      labels[k] = typeof v === 'string' ? v : Array.isArray(v) ? v.map((x) => (typeof x === 'string' ? x : '')) : null;
    }
  }
  const content = Array.isArray(value.content)
    ? value.content.filter(isDocumentPart).map((c) => ({
        type: str(c.type),
        key: str(c.key) || undefined,
        version: typeof c.version === 'string' ? c.version : null,
        sections: Array.isArray(c.sections)
          ? c.sections
              .filter(isRecord)
              .map((s) => ({ id: str(s.id), data_version: typeof s.data_version === 'string' ? s.data_version : null }))
          : [],
        sections_truncated: c.sections_truncated === true,
      }))
    : [];
  return {
    queue: str(value.queue),
    cycle_id: str(value.cycle_id),
    content,
    questionnaire,
    outcome: str(value.outcome),
    submitted_by: isRecord(value.submitted_by)
      ? { user: str(value.submitted_by.user), kind: str(value.submitted_by.kind), via: str(value.submitted_by.via) }
      : null,
    submitted_at: str(value.submitted_at) || null,
    answers: parseAnswers(value.answers),
    labels,
    drafts: parseDrafts(value.drafts),
  };
};

/** A submitted item's result, or null. */
export const parseResult = (raw: unknown): ReviewResult | null => parseResultValue(parseJsonValue(raw));

/** The earlier results of the document's current processing, oldest first. */
export const parseEarlierResults = (raw: unknown): EarlierResult[] => {
  const value = parseJsonValue(raw);
  if (!Array.isArray(value)) return [];
  return value.filter(isRecord).flatMap((entry) => {
    const result = parseResultValue(entry.result);
    if (!result) return [];
    const notes = Array.isArray(entry.notes)
      ? entry.notes.filter(isRecord).map((n) => ({ at: str(n.at), event: str(n.event), actor: str(n.actor), note: str(n.note) }))
      : [];
    return [{ result, notes }];
  });
};

/** A queue's or an item's extracted-data setting; anything unknown reads as the default, edit. */
export const extractedDataMode = (raw: string | null | undefined): ExtractedDataMode =>
  EXTRACTED_DATA_MODES.find((m) => m === raw) ?? 'edit';

/** A queue's or an item's document-pages setting; anything unknown reads as the default, shown. */
export const documentPagesMode = (raw: string | null | undefined): DocumentPagesMode =>
  DOCUMENT_PAGES_MODES.find((m) => m === raw) ?? 'shown';

/** Whether a questionnaire asks anything. */
export const hasQuestions = (q: Questionnaire | null | undefined): q is Questionnaire => !!q && q.questions.length > 0;

/**
 * Whether an item's finishing button reads Submit rather than Process Changes: it does
 * when the item has a questionnaire, or when its extracted data isn't Edit.
 */
export const finishesWithSubmit = (questionnaire: Questionnaire | null | undefined, extractedData: ExtractedDataMode): boolean =>
  hasQuestions(questionnaire) || extractedData !== 'edit';

/**
 * A key generated from a label, unique among `taken`, as the service generates one:
 * "Approve this name change?" -> "approve_this_name_change".
 */
export const keyFromLabel = (label: string, taken: readonly string[] = []): string => {
  let base = (label || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '');
  if (!base || !/^[a-z]/.test(base)) base = `q_${base}`.replace(/_+$/, '');
  base = base.slice(0, MAX_KEY_LENGTH).replace(/_+$/, '');
  const used = new Set(taken);
  if (!used.has(base)) return base;
  for (let n = 2; n < 1000; n += 1) {
    const suffix = `_${n}`;
    const candidate = `${base.slice(0, MAX_KEY_LENGTH - suffix.length).replace(/_+$/, '')}${suffix}`;
    if (!used.has(candidate)) return candidate;
  }
  return base;
};

/** No answer: null, an empty list, or text that is empty or only spaces. */
export const isUnanswered = (value: AnswerValue | undefined): boolean => {
  if (typeof value === 'string') return !value.trim();
  return value == null || (Array.isArray(value) && value.length === 0);
};

/** Whether an answer to a condition's source question satisfies it. An unanswered source satisfies none, `is_not` included. */
export const conditionHolds = (condition: ShowWhen, answer: AnswerValue | undefined): boolean => {
  if (answer == null || Array.isArray(answer) || typeof answer === 'number') return false;
  const matches = condition.values.includes(answer);
  return condition.operator === 'is_not' ? !matches : matches;
};

/**
 * The keys of the questions shown for these answers, in order. A question hidden by its
 * condition counts as unanswered, so a chain of conditions hides everything below a
 * hidden question, as the service decides.
 */
export const visibleKeys = (questionnaire: Questionnaire, answers: Answers): Set<string> => {
  const seen: Answers = {};
  const visible = new Set<string>();
  for (const question of questionnaire.questions) {
    const condition = question.show_when;
    const shown = !condition || conditionHolds(condition, seen[condition.question]);
    seen[question.key] = shown ? (answers[question.key] ?? null) : null;
    if (shown) visible.add(question.key);
  }
  return visible;
};

/** The answers with every hidden question's answer cleared (null), as the service saves them. */
export const withHiddenCleared = (questionnaire: Questionnaire, answers: Answers): Answers => {
  const visible = visibleKeys(questionnaire, answers);
  const next: Answers = { ...answers };
  for (const question of questionnaire.questions) {
    if (!visible.has(question.key) && next[question.key] != null) next[question.key] = null;
  }
  return next;
};

/** Why an answer isn't valid for its question, or null. Unanswered is not a problem here: see `unansweredRequired`. */
export type AnswerProblem = 'tooLong' | 'belowMinimum' | 'aboveMaximum' | 'notANumber' | 'notADate';

export const answerProblem = (question: Question, value: AnswerValue | undefined): AnswerProblem | null => {
  if (isUnanswered(value)) return null;
  if (question.type === 'text' && typeof value === 'string' && value.length > (question.max_length ?? MAX_TEXT_LENGTH)) return 'tooLong';
  if (question.type === 'number') {
    if (typeof value !== 'number' || !Number.isFinite(value)) return 'notANumber';
    if (question.minimum != null && value < question.minimum) return 'belowMinimum';
    if (question.maximum != null && value > question.maximum) return 'aboveMaximum';
  }
  if (question.type === 'date' && (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value))) return 'notADate';
  return null;
};

/** The questions shown and required that have no answer, in order. */
export const unansweredRequired = (questionnaire: Questionnaire, answers: Answers): Question[] => {
  const visible = visibleKeys(questionnaire, answers);
  return questionnaire.questions.filter((q) => q.required && visible.has(q.key) && isUnanswered(answers[q.key]));
};

/** The keys an ANSWERS_INVALID refusal names ("...: the answers are not valid: key (reason), key (reason)"), with each reason. */
export const refusedAnswers = (message: string): { key: string; reason: string }[] => {
  const at = message.indexOf('the answers are not valid:');
  if (at < 0) return [];
  const list = message.slice(at + 'the answers are not valid:'.length).trim();
  // A reason may hold parentheses ("not a date (YYYY-MM-DD)"): it runs to the ")" before the
  // next "name (" or the end (a final period or line break allowed). A name is whatever
  // the service put there, a key it does not know included, so it is not held to the key rule.
  return [...list.matchAll(/(?:^|, )([^,()]+?) \((.*?)\)(?=, [^,()]+? \(|[\s.]*$)/g)].map((m) => ({
    key: m[1],
    reason: m[2],
  }));
};
