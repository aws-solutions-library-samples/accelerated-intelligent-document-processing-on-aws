// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The outcome of a routing rule as the editor holds it: read from actions and stored as
 * actions, the outcomes, start steps and settings a stage offers, and what the editor
 * refuses before the server sees it.
 */

import { describe, expect, it } from 'vitest';

import {
  OVERRIDE_KEYS,
  actionsOf,
  outcomeKindsFor,
  outcomeOf,
  outcomeProblems,
  outcomeValid,
  overrideKeysFor,
  parseOverrideValue,
  sameOutcome,
  startStepsFor,
  type OutcomeDraft,
} from '../routing-actions';
import { HOOK_RESULT_PATH_PATTERN, inputsForStage, routingInput } from '../routing-types';

const draft = (over: Partial<OutcomeDraft>): OutcomeDraft => ({
  kind: 'no_review',
  queue: '',
  startAt: '',
  profile: '',
  overrides: [],
  ...over,
});

describe('an outcome read from actions', () => {
  it('is its first action of a known type', () => {
    expect(outcomeOf([{ type: 'review_queue', queue: 'claims' }])).toEqual(draft({ kind: 'queue', queue: 'claims' }));
    expect(outcomeOf([{ type: 'notify' }, { type: 'run_from', start_at: 'extraction', profile: 'plain-text' }])).toEqual(
      draft({ kind: 'run_from', startAt: 'extraction', profile: 'plain-text' }),
    );
    expect(outcomeOf([{ type: 'override', overrides: { 'extraction.model': 'm', 'summarization.enabled': false } }])).toEqual(
      draft({
        kind: 'override',
        overrides: [
          { key: 'extraction.model', value: 'm' },
          { key: 'summarization.enabled', value: 'false' },
        ],
      }),
    );
  });

  it('is no action when there is none, or none the editor knows', () => {
    expect(outcomeOf([])).toEqual(draft({}));
    expect(outcomeOf([{ type: 'notify', queue: 'ops' }])).toEqual(draft({}));
  });
});

describe('an outcome stored as actions', () => {
  it('is one action, or none', () => {
    expect(actionsOf(draft({ kind: 'queue', queue: 'claims' }))).toEqual([{ type: 'review_queue', queue: 'claims' }]);
    expect(actionsOf(draft({ kind: 'no_review', queue: 'claims' }))).toEqual([]);
    expect(actionsOf(draft({ kind: 'run_from', startAt: 'classification', profile: 'plain-text' }))).toEqual([
      { type: 'run_from', start_at: 'classification', profile: 'plain-text' },
    ]);
  });

  it('types the value of each override by its setting, and keeps one it cannot read as typed', () => {
    const stored = actionsOf(
      draft({
        kind: 'run_from',
        startAt: 'extraction',
        overrides: [
          { key: 'extraction.model', value: ' us.anthropic.claude-sonnet ' },
          { key: 'extraction.temperature', value: '0.5' },
          { key: 'summarization.max_tokens', value: '4096' },
          { key: 'summarization.enabled', value: 'false' },
          { key: 'extraction.top_p', value: 'high' },
        ],
      }),
    );

    expect(stored).toEqual([
      {
        type: 'run_from',
        start_at: 'extraction',
        overrides: {
          'extraction.model': 'us.anthropic.claude-sonnet',
          'extraction.temperature': 0.5,
          'summarization.max_tokens': 4096,
          'summarization.enabled': false,
          'extraction.top_p': 'high',
        },
      },
    ]);
  });

  it('reads back as the same outcome', () => {
    const outcome = draft({ kind: 'override', overrides: [{ key: 'summarization.enabled', value: 'true' }] });

    expect(sameOutcome(outcomeOf(actionsOf(outcome)), outcome)).toBe(true);
    expect(sameOutcome(outcome, { ...outcome, kind: 'no_review' })).toBe(false);
  });
});

describe('what a stage offers', () => {
  it('is a queue, no review or a new run at the Review Routing step; no action, a new run or an override at a hook point', () => {
    expect(outcomeKindsFor('after_policy_rule_validation')).toEqual(['queue', 'no_review', 'run_from']);
    expect(outcomeKindsFor('post_ocr')).toEqual(['no_review', 'run_from', 'override']);
    expect(outcomeKindsFor('post_extraction')).toEqual(['no_review', 'run_from', 'override']);
  });

  it('starts a new run at the step after the stage, or an earlier one', () => {
    expect(startStepsFor('post_ocr')).toEqual(['classification']);
    expect(startStepsFor('post_classification')).toEqual(['classification', 'extraction']);
    expect(startStepsFor('post_extraction')).toEqual(['classification', 'extraction', 'assessment', 'policy_rule_validation']);
    expect(startStepsFor('post_rule_validation')).toEqual(['classification', 'extraction', 'assessment', 'policy_rule_validation']);
    expect(startStepsFor('after_policy_rule_validation')).toEqual(startStepsFor('post_rule_validation'));
  });

  it('runs again from policy rule validation only in Blueprint mode, as the server allows', () => {
    expect(startStepsFor('post_rule_validation', true)).toEqual(['policy_rule_validation']);
    expect(startStepsFor('after_policy_rule_validation', true)).toEqual(['policy_rule_validation']);
    expect(outcomeProblems(draft({ kind: 'run_from', profile: 'p', startAt: 'extraction' }), 'post_rule_validation', true).startAt).toBe(
      'notInBlueprintMode',
    );
    expect(
      outcomeValid(
        outcomeProblems(draft({ kind: 'run_from', profile: 'p', startAt: 'policy_rule_validation' }), 'post_rule_validation', true),
      ),
    ).toBe(true);
  });

  it('overrides the settings of the steps still to run', () => {
    const steps = (keys: { step: string }[]): string[] => [...new Set(keys.map((entry) => entry.step))];

    expect(steps(overrideKeysFor({ kind: 'override', startAt: '' }, 'post_ocr'))).toEqual([
      'classification',
      'extraction',
      'assessment',
      'summarization',
    ]);
    expect(steps(overrideKeysFor({ kind: 'override', startAt: '' }, 'post_classification'))).toEqual([
      'extraction',
      'assessment',
      'summarization',
    ]);
    expect(steps(overrideKeysFor({ kind: 'override', startAt: '' }, 'post_extraction'))).toEqual(['summarization']);
    expect(steps(overrideKeysFor({ kind: 'override', startAt: '' }, 'post_rule_validation'))).toEqual(['summarization']);
    expect(steps(overrideKeysFor({ kind: 'run_from', startAt: 'assessment' }, 'after_policy_rule_validation'))).toEqual([
      'assessment',
      'summarization',
    ]);
  });

  it('holds the settings the configuration has: no max_tokens for extraction, and no switch for assessment', () => {
    const keys = OVERRIDE_KEYS.map((entry) => entry.key);

    expect(keys).toContain('classification.combined.llm.model');
    expect(keys).toContain('extraction.confidence.temperature');
    expect(keys).toContain('summarization.enabled');
    expect(keys).not.toContain('extraction.max_tokens');
    expect(keys).not.toContain('extraction.confidence.enabled');
  });

  it('offers the result of an earlier hook as an input at a hook point only', () => {
    const names = (stage: string): string[] => inputsForStage(stage).map((input) => input.name);

    expect(names('post_ocr')).toContain('hook_result');
    expect(names('after_policy_rule_validation')).not.toContain('hook_result');
  });

  it('offers the inputs the catalogue gives a stage, as the server checks them', () => {
    const names = (stage: string): string[] => inputsForStage(stage).map((input) => input.name);

    // After OCR the document has no classes, sections or extracted values yet.
    expect(names('post_ocr')).toEqual(['page_count', 'route_missing_required_fields', 'processing_mode', 'hook_result']);
    expect(names('post_classification')).toContain('document_class');
    expect(names('post_classification')).not.toContain('field_value');
    // A section is reviewed once its extracted result is confirmed.
    expect(names('post_classification')).not.toContain('reviewed');
    expect(names('post_extraction')).toEqual(expect.arrayContaining(['field_value', 'reviewed', 'section_classes', 'hook_result']));
    expect(names('post_extraction')).not.toContain('policy_rule_verdict');
    expect(names('post_rule_validation')).toContain('policy_rule_verdict');
  });

  it('offers the review result and reason at the Review Routing step only', () => {
    for (const stage of ['post_ocr', 'post_classification', 'post_extraction', 'post_rule_validation']) {
      const names = inputsForStage(stage).map((input) => input.name);
      expect(names, stage).not.toContain('review_result');
      expect(names, stage).not.toContain('review_reason');
    }
    expect(inputsForStage('after_policy_rule_validation').map((input) => input.name)).toEqual(
      expect.arrayContaining(['review_result', 'review_reason']),
    );
  });

  it('adds the hook result input while the catalogue lacks it, at the hook stages the server reads it', () => {
    expect(routingInput('hook_result')).toMatchObject({
      needs_path: true,
      path_kind: 'hook_result',
      stages: ['post_ocr', 'post_classification', 'post_extraction', 'post_rule_validation'],
    });
  });

  it('reads a hook result path as the server does: a feature id, then one to four keys', () => {
    expect(HOOK_RESULT_PATH_PATTERN.test('ocr-scorer.ocr_quality')).toBe(true);
    expect(HOOK_RESULT_PATH_PATTERN.test('ocr-scorer.a.b.c.d')).toBe(true);
    expect(HOOK_RESULT_PATH_PATTERN.test('ocr-scorer')).toBe(false);
    expect(HOOK_RESULT_PATH_PATTERN.test('ocr-scorer.a.b.c.d.e')).toBe(false);
    expect(HOOK_RESULT_PATH_PATTERN.test('ocr scorer.quality')).toBe(false);
    expect(HOOK_RESULT_PATH_PATTERN.test('.quality')).toBe(false);
  });
});

describe('an override value', () => {
  it.each([
    ['extraction.temperature', '1', 1],
    ['extraction.top_k', '12.5', 12.5],
    ['summarization.max_tokens', '1', 1],
    ['summarization.enabled', 'true', true],
    ['summarization.model', 'm', 'm'],
  ])('%s takes %j', (key, text, value) => {
    expect(parseOverrideValue(key, text)).toEqual({ value });
  });

  it.each([
    ['extraction.temperature', '1.5', 'ratio'],
    ['extraction.top_k', '-1', 'number'],
    ['summarization.max_tokens', '2.5', 'count'],
    ['summarization.enabled', 'yes', 'boolean'],
    ['extraction.model', '  ', 'required'],
  ])('%s refuses %j', (key, text, problem) => {
    expect(parseOverrideValue(key, text)).toEqual({ problem });
  });
});

describe('what the editor refuses', () => {
  it('is a queue outcome with no queue', () => {
    expect(outcomeProblems(draft({ kind: 'queue' })).queue).toBe('required');
  });

  it('is a new run with no start step, or one that is not the next step or earlier', () => {
    expect(outcomeProblems(draft({ kind: 'run_from', profile: 'p' }), 'post_ocr').startAt).toBe('required');
    expect(outcomeProblems(draft({ kind: 'run_from', profile: 'p', startAt: 'extraction' }), 'post_ocr').startAt).toBe('notHere');
  });

  it('is a new run that names neither another profile nor a setting', () => {
    expect(outcomeProblems(draft({ kind: 'run_from', startAt: 'classification' })).target).toBe('profileOrOverrides');
    expect(outcomeValid(outcomeProblems(draft({ kind: 'run_from', startAt: 'classification', profile: 'p' })))).toBe(true);
  });

  it('is an override with no setting, a setting twice, or one the stage does not offer', () => {
    expect(outcomeProblems(draft({ kind: 'override' }), 'post_ocr').overrides).toBe('required');
    const problems = outcomeProblems(
      draft({
        kind: 'override',
        overrides: [
          { key: 'extraction.model', value: 'a' },
          { key: 'extraction.model', value: 'b' },
          { key: 'classification.combined.llm.model', value: 'c' },
          { key: '', value: '' },
        ],
      }),
      'post_classification',
    );

    expect(problems.rows).toEqual([
      { key: 'duplicate' },
      { key: 'duplicate' },
      { key: 'notAllowed' },
      { key: 'required', value: 'required' },
    ]);
    expect(outcomeValid(problems)).toBe(false);
  });

  it('is an override at a stage that takes one, with settings of the steps after it', () => {
    const at = (stage: string, key: string) => outcomeProblems(draft({ kind: 'override', overrides: [{ key, value: 'false' }] }), stage);

    expect(outcomeValid(at('post_ocr', 'summarization.enabled'))).toBe(true);
    expect(outcomeValid(at('post_extraction', 'summarization.enabled'))).toBe(true);
    expect(at('post_extraction', 'extraction.model').rows).toEqual([{ key: 'notAllowed' }]);
    expect(outcomeProblems(draft({ kind: 'override', overrides: [] }), 'post_ocr').overrides).toBe('required');
  });

  it('is an outcome the stage does not take', () => {
    expect(outcomeProblems(draft({ kind: 'queue', queue: 'q' }), 'post_ocr').kind).toBe('notHere');
    expect(outcomeProblems(draft({ kind: 'override', overrides: [{ key: 'summarization.enabled', value: 'false' }] })).kind).toBe(
      'notHere',
    );
  });
});
