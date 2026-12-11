// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A production review item's questionnaire answers on the edit page: the answers as the
// person types them, with the answers of questions a Show when condition hides cleared at
// once, and the text of the item's editable draft parts as the person edits it, autosaved
// together as a draft (saveReviewAnswers, debounced, sent with the revision they were
// edited from). A save refused with STALE_ANSWERS (someone saved newer answers, in
// another tab for instance) reloads the item and takes its answers. The first save of an
// Admin on an unassigned item assigns it to them first, as a field correction does.
// `check` gives the required questions left unanswered, which the page names before it
// lets Submit go ahead; the service checks again and its refusal (ANSWERS_INVALID) is
// marked on the questions it names.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';

import type { ReviewItem, ReviewItemDetail } from '../../graphql/generated/operation-types';
import {
  answerProblem,
  hasQuestions,
  parseAnswers,
  parseDrafts,
  parseQuestionnaire,
  unansweredRequired,
  withHiddenCleared,
  type AnswerValue,
  type Answers,
  type Drafts,
  type Question,
  type Questionnaire,
} from '../questionnaire/questionnaire';
import { reviewErrorCode, saveAnswers } from '../review-queues/review-api';
import { AUTOSAVE_MS } from './production-item-edit-adapter';

const logger = new ConsoleLogger('ReviewAnswers');

export type AnswersSaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'failed';

/**
 * How waiting for the answers to be saved ended: saved; `stale`, newer answers were found
 * and are now on screen (so what the person saw is not what is saved, and nothing that
 * sends answers should go ahead); or `failed`, the save failed, with the reason in
 * `saveError` and the answers left as typed.
 */
export type FlushOutcome = 'saved' | 'stale' | 'failed';

export interface ReviewAnswers {
  /** The item's questionnaire version, when it asks anything. */
  questionnaire: Questionnaire | null;
  answers: Answers;
  setAnswer: (key: string, value: AnswerValue) => void;
  /** The edited text of the item's editable draft parts, by name, saved with the answers. */
  drafts: Drafts;
  setDraft: (name: string, text: string) => void;
  saveState: AnswersSaveState;
  /** Why the last save failed. */
  saveError: unknown;
  /** Newer answers were found on save and reloaded. */
  stale: boolean;
  clearStale: () => void;
  /** Mark each question in error on the panel: after a Submit was held or refused. */
  showErrors: boolean;
  /** The service's reasons for the answers it refused, by question key. */
  refused: Record<string, string>;
  setRefused: (refused: Record<string, string>) => void;
  /** The questions Submit can't go ahead without, required and unanswered, and answered but not valid. Marks them. */
  check: () => { missing: Question[]; invalid: Question[] };
  /** Wait for any answers not yet saved to be saved, and say how that ended. */
  flush: () => Promise<FlushOutcome>;
  /**
   * Cancel a pending autosave without ending anything: before an action that must not race
   * a save (Send back). What was typed stays unsaved, and the next flush or edit saves it.
   */
  hold: () => void;
  /**
   * The review ended (completed, rejected, skipped or sent back): nothing more is saved,
   * whatever is pending, since the item is no longer held.
   */
  settled: () => void;
  /** The answers as they are now, including an edit made since the last render. */
  current: () => Answers;
  /** The drafts as they are now. */
  currentDrafts: () => Drafts;
}

interface UseReviewAnswersArgs {
  detail: ReviewItemDetail | null;
  /** Before the first save: assigns an unassigned item to an Admin; false when someone else got it. */
  ensureAssigned: () => Promise<boolean>;
  reload: () => Promise<ReviewItemDetail | null>;
  autosaveMs?: number;
}

const useReviewAnswers = ({ detail, ensureAssigned, reload, autosaveMs = AUTOSAVE_MS }: UseReviewAnswersArgs): ReviewAnswers => {
  const parsed = useMemo(() => parseQuestionnaire(detail?.questionnaire), [detail?.questionnaire]);
  const questionnaire = hasQuestions(parsed) ? parsed : null;
  const [answers, setAnswers] = useState<Answers>(() => parseAnswers(detail?.answers));
  const [drafts, setDrafts] = useState<Drafts>(() => parseDrafts(detail?.drafts));
  const [saveState, setSaveState] = useState<AnswersSaveState>('idle');
  const [saveError, setSaveError] = useState<unknown>(null);
  const [stale, setStale] = useState(false);
  const [showErrors, setShowErrors] = useState(false);
  const [refused, setRefused] = useState<Record<string, string>>({});
  const answersRef = useRef(answers);
  const draftsRef = useRef(drafts);
  const revisionRef = useRef<number>(detail?.answersRevision ?? 0);
  // Every edit takes a number; a save that finishes with no edit after it adopts the server's copy.
  const editSeq = useRef(0);
  const savedSeq = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inFlight = useRef<Promise<FlushOutcome> | null>(null);
  const itemRef = useRef<ReviewItem | null>(detail?.item ?? null);
  // Bumped on a new cycle: a save started for the old one is then ignored.
  const epoch = useRef(0);
  // The review ended here: no further save.
  const ended = useRef(false);
  // How many saves have found newer answers: a flush during which this grows ends stale,
  // whichever of the saves it waited for found them.
  const staleCount = useRef(0);
  const cycle = `${detail?.item.objectKey ?? ''}#${detail?.item.cycleId ?? ''}`;

  const adopt = useCallback((next: Answers, revision: number, nextDrafts: Drafts) => {
    answersRef.current = next;
    draftsRef.current = nextDrafts;
    revisionRef.current = revision;
    setAnswers(next);
    setDrafts(nextDrafts);
  }, []);

  // Another item, or another cycle of the same document: start from its saved answers.
  useEffect(() => {
    itemRef.current = detail?.item ?? null;
  }, [detail?.item]);
  useEffect(() => {
    // A save waiting for the old cycle would be sent for this one (and could assign it).
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    inFlight.current = null;
    epoch.current += 1;
    ended.current = false;
    editSeq.current = 0;
    savedSeq.current = 0;
    setShowErrors(false);
    setRefused({});
    setSaveState('idle');
    adopt(parseAnswers(detail?.answers), detail?.answersRevision ?? 0, parseDrafts(detail?.drafts));
  }, [cycle]);
  // A read that brings newer answers (a poll after another tab saved) replaces them, unless
  // there are edits here not saved yet: their save is then refused as stale, and reloads.
  useEffect(() => {
    const revision = detail?.answersRevision ?? 0;
    if (revision > revisionRef.current && editSeq.current === savedSeq.current)
      adopt(parseAnswers(detail?.answers), revision, parseDrafts(detail?.drafts));
  }, [detail?.answersRevision]);

  const save = useCallback(async (): Promise<FlushOutcome> => {
    const item = itemRef.current;
    if (!item || !questionnaire || ended.current) return 'saved';
    // Queued behind a save that reloaded newer answers, with nothing typed since: saving
    // now would save someone else's answers as this person's.
    if (editSeq.current === savedSeq.current) return 'saved';
    const seq = editSeq.current;
    const started = epoch.current;
    const current = () => started === epoch.current && !ended.current;
    setSaveState('saving');
    try {
      if (!(await ensureAssigned())) {
        if (current()) setSaveState('failed');
        return 'failed';
      }
      if (!current()) return 'saved';
      const draft = await saveAnswers(item, answersRef.current, revisionRef.current, draftsRef.current);
      if (!current()) return 'saved';
      revisionRef.current = draft.revision;
      savedSeq.current = Math.max(savedSeq.current, seq);
      // The service clears what a condition hides, as this page already did; take its copy
      // only when nothing was typed while it saved.
      if (editSeq.current === seq) adopt(parseAnswers(draft.answers), draft.revision, parseDrafts(draft.drafts));
      setSaveError(null);
      setSaveState(editSeq.current === seq ? 'saved' : 'pending');
      return 'saved';
    } catch (err) {
      if (!current()) return 'saved';
      if (reviewErrorCode(err) === 'STALE_ANSWERS') {
        const fresh = await reload();
        if (!current()) return 'stale';
        staleCount.current += 1;
        setStale(true);
        if (!fresh) {
          // The newer answers could not be read: keep what is on screen, and say it is not saved.
          setSaveError(err);
          setSaveState('failed');
          return 'stale';
        }
        savedSeq.current = editSeq.current;
        adopt(parseAnswers(fresh.answers), fresh.answersRevision ?? revisionRef.current, parseDrafts(fresh.drafts));
        setSaveState('saved');
        return 'stale';
      }
      logger.error('saveReviewAnswers failed');
      setSaveError(err);
      setSaveState('failed');
      return 'failed';
    }
  }, [questionnaire, ensureAssigned, reload, adopt]);

  /** Run a save after any in flight, so saves go one at a time and in order. */
  const queueSave = useCallback((): Promise<FlushOutcome> => {
    const run = (inFlight.current ?? Promise.resolve()).then(save);
    const tracked = run.finally(() => {
      if (inFlight.current === tracked) inFlight.current = null;
    });
    inFlight.current = tracked;
    return tracked;
  }, [save]);

  const flush = useCallback(async (): Promise<FlushOutcome> => {
    if (timer.current) {
      clearTimeout(timer.current);
      timer.current = null;
    }
    if (ended.current) return 'saved';
    const before = staleCount.current;
    let outcome: FlushOutcome = 'saved';
    if (editSeq.current !== savedSeq.current) outcome = await queueSave();
    else if (inFlight.current) outcome = await inFlight.current;
    return staleCount.current !== before ? 'stale' : outcome;
  }, [queueSave]);

  /** An edit was made: it is saved AUTOSAVE_MS after the last one. */
  const edited = useCallback(() => {
    editSeq.current += 1;
    setSaveState('pending');
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      timer.current = null;
      void queueSave();
    }, autosaveMs);
  }, [queueSave, autosaveMs]);

  const setAnswer = useCallback(
    (key: string, value: AnswerValue) => {
      if (!questionnaire || ended.current) return;
      const next = withHiddenCleared(questionnaire, { ...answersRef.current, [key]: value });
      answersRef.current = next;
      setAnswers(next);
      setRefused((r) => {
        if (!(key in r)) return r;
        const { [key]: _, ...rest } = r;
        return rest;
      });
      edited();
    },
    [questionnaire, edited],
  );

  const setDraft = useCallback(
    (name: string, text: string) => {
      if (!questionnaire || ended.current) return;
      draftsRef.current = { ...draftsRef.current, [name]: text };
      setDrafts(draftsRef.current);
      edited();
    },
    [questionnaire, edited],
  );

  // Leaving the page saves what was typed since the last save.
  const flushRef = useRef(flush);
  flushRef.current = flush;
  useEffect(
    () => () => {
      void flushRef.current();
    },
    [],
  );

  const check = useCallback((): { missing: Question[]; invalid: Question[] } => {
    if (!questionnaire) return { missing: [], invalid: [] };
    setShowErrors(true);
    const current = answersRef.current;
    const missing = unansweredRequired(questionnaire, current);
    const invalid = questionnaire.questions.filter((q) => !missing.includes(q) && answerProblem(q, current[q.key]) !== null);
    return { missing, invalid };
  }, [questionnaire]);

  const clearStale = useCallback(() => setStale(false), []);
  const hold = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }, []);
  const settled = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    ended.current = true;
    savedSeq.current = editSeq.current;
  }, []);
  const current = useCallback(() => answersRef.current, []);
  const currentDrafts = useCallback(() => draftsRef.current, []);

  return {
    questionnaire,
    answers,
    setAnswer,
    drafts,
    setDraft,
    saveState,
    saveError,
    stale,
    clearStale,
    showErrors,
    refused,
    setRefused,
    check,
    flush,
    hold,
    settled,
    current,
    currentDrafts,
  };
};

export default useReviewAnswers;
