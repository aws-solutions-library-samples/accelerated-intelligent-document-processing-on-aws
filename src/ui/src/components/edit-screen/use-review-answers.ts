// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A production review item's questionnaire answers on the edit page: the answers as the
// person types them, with the answers of questions a Show when condition hides cleared at
// once, autosaved as a draft (saveReviewAnswers, debounced, sent with the revision they
// were edited from). A save refused with STALE_ANSWERS (someone saved newer answers, in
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
  parseQuestionnaire,
  unansweredRequired,
  withHiddenCleared,
  type AnswerValue,
  type Answers,
  type Question,
  type Questionnaire,
} from '../questionnaire/questionnaire';
import { reviewErrorCode, saveAnswers } from '../review-queues/review-api';
import { AUTOSAVE_MS } from './production-item-edit-adapter';

const logger = new ConsoleLogger('ReviewAnswers');

export type AnswersSaveState = 'idle' | 'pending' | 'saving' | 'saved' | 'failed';

export interface ReviewAnswers {
  /** The item's questionnaire version, when it asks anything. */
  questionnaire: Questionnaire | null;
  answers: Answers;
  setAnswer: (key: string, value: AnswerValue) => void;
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
  /** The questions Submit can't go ahead without: required and unanswered, or answered out of range. Marks them. */
  check: () => Question[];
  /** Wait for any answers not yet saved to be saved. */
  flush: () => Promise<void>;
  /** Drop answers not yet saved: the review ended in a way that discards them (Send back). */
  discard: () => void;
  /** The answers as they are now, including an edit made since the last render. */
  current: () => Answers;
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
  const [saveState, setSaveState] = useState<AnswersSaveState>('idle');
  const [saveError, setSaveError] = useState<unknown>(null);
  const [stale, setStale] = useState(false);
  const [showErrors, setShowErrors] = useState(false);
  const [refused, setRefused] = useState<Record<string, string>>({});
  const answersRef = useRef(answers);
  const revisionRef = useRef<number>(detail?.answersRevision ?? 0);
  // Every edit takes a number; a save that finishes with no edit after it adopts the server's copy.
  const editSeq = useRef(0);
  const savedSeq = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const inFlight = useRef<Promise<void> | null>(null);
  const itemRef = useRef<ReviewItem | null>(detail?.item ?? null);
  const cycle = `${detail?.item.objectKey ?? ''}#${detail?.item.cycleId ?? ''}`;

  const adopt = useCallback((next: Answers, revision: number) => {
    answersRef.current = next;
    revisionRef.current = revision;
    setAnswers(next);
  }, []);

  // Another item, or another cycle of the same document: start from its saved answers.
  useEffect(() => {
    itemRef.current = detail?.item ?? null;
  }, [detail?.item]);
  useEffect(() => {
    editSeq.current = 0;
    savedSeq.current = 0;
    setShowErrors(false);
    setRefused({});
    setSaveState('idle');
    adopt(parseAnswers(detail?.answers), detail?.answersRevision ?? 0);
  }, [cycle]);
  // A read that brings newer answers (a poll after another tab saved) replaces them, unless
  // there are edits here not saved yet: their save is then refused as stale, and reloads.
  useEffect(() => {
    const revision = detail?.answersRevision ?? 0;
    if (revision > revisionRef.current && editSeq.current === savedSeq.current) adopt(parseAnswers(detail?.answers), revision);
  }, [detail?.answersRevision]);

  const save = useCallback(async (): Promise<void> => {
    const item = itemRef.current;
    if (!item || !questionnaire) return;
    const seq = editSeq.current;
    setSaveState('saving');
    try {
      if (!(await ensureAssigned())) {
        setSaveState('failed');
        return;
      }
      const draft = await saveAnswers(item, answersRef.current, revisionRef.current);
      revisionRef.current = draft.revision;
      savedSeq.current = Math.max(savedSeq.current, seq);
      // The service clears what a condition hides, as this page already did; take its copy
      // only when nothing was typed while it saved.
      if (editSeq.current === seq) adopt(parseAnswers(draft.answers), draft.revision);
      setSaveError(null);
      setSaveState(editSeq.current === seq ? 'saved' : 'pending');
    } catch (err) {
      if (reviewErrorCode(err) === 'STALE_ANSWERS') {
        const fresh = await reload();
        savedSeq.current = editSeq.current;
        adopt(parseAnswers(fresh?.answers), fresh?.answersRevision ?? revisionRef.current);
        setStale(true);
        setSaveState('saved');
        return;
      }
      logger.error('saveReviewAnswers failed');
      setSaveError(err);
      setSaveState('failed');
    }
  }, [questionnaire, ensureAssigned, reload, adopt]);

  /** Run a save after any in flight, so saves go one at a time and in order. */
  const queueSave = useCallback((): Promise<void> => {
    const run = (inFlight.current ?? Promise.resolve()).then(save);
    const tracked = run.finally(() => {
      if (inFlight.current === tracked) inFlight.current = null;
    });
    inFlight.current = tracked;
    return tracked;
  }, [save]);

  const flush = useCallback(async (): Promise<void> => {
    if (timer.current) {
      clearTimeout(timer.current);
      timer.current = null;
    }
    if (editSeq.current !== savedSeq.current) await queueSave();
    else if (inFlight.current) await inFlight.current;
  }, [queueSave]);

  const setAnswer = useCallback(
    (key: string, value: AnswerValue) => {
      if (!questionnaire) return;
      const next = withHiddenCleared(questionnaire, { ...answersRef.current, [key]: value });
      answersRef.current = next;
      editSeq.current += 1;
      setAnswers(next);
      setSaveState('pending');
      setRefused((r) => {
        if (!(key in r)) return r;
        const { [key]: _, ...rest } = r;
        return rest;
      });
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => {
        timer.current = null;
        void queueSave();
      }, autosaveMs);
    },
    [questionnaire, queueSave, autosaveMs],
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

  const check = useCallback((): Question[] => {
    if (!questionnaire) return [];
    setShowErrors(true);
    const current = answersRef.current;
    const missing = unansweredRequired(questionnaire, current);
    const invalid = questionnaire.questions.filter((q) => !missing.includes(q) && answerProblem(q, current[q.key]) !== null);
    return [...missing, ...invalid];
  }, [questionnaire]);

  const clearStale = useCallback(() => setStale(false), []);
  const discard = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    savedSeq.current = editSeq.current;
  }, []);
  const current = useCallback(() => answersRef.current, []);

  return {
    questionnaire,
    answers,
    setAnswer,
    saveState,
    saveError,
    stale,
    clearStale,
    showErrors,
    refused,
    setRefused,
    check,
    flush,
    discard,
    current,
  };
};

export default useReviewAnswers;
