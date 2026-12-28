// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Workflow tab's graph of a profile. The default profile is the Pipeline mode system
 * defaults, read from lib/idp_common_pkg and merged the way their `_inherits` lists say,
 * so the test follows the shipped defaults rather than a copy of them. Steps that are off
 * are left out until disabled items are asked for. Hooks sit where the state machine runs
 * them. Review Routing is a decision with its rows in table order, an edge from each row
 * to its queue, each queue once, and the review of a held document. Blueprint mode has its
 * own first step. Routing tables at other stages are read generically.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import yaml from 'js-yaml';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { buildWorkflowGraph, shortModelId, type WorkflowGraph, type WorkflowNode, type WorkflowText } from '../workflow-graph';

type Rec = Record<string, unknown>;

const DEFAULTS_DIR = join(__dirname, '../../../../../../lib/idp_common_pkg/idp_common/config/system_defaults');

const isRecord = (value: unknown): value is Rec => Boolean(value) && typeof value === 'object' && !Array.isArray(value);

const deepMerge = (base: Rec, over: Rec): Rec =>
  Object.fromEntries(
    [...new Set([...Object.keys(base), ...Object.keys(over)])].map((key) => {
      const [a, b] = [base[key], over[key]];
      if (!(key in over)) return [key, a];
      return [key, isRecord(a) && isRecord(b) ? deepMerge(a, b) : b];
    }),
  );

/** A system defaults file with its `_inherits` resolved: the inherited files in order, then its own keys. */
const loadDefaults = (file: string): Rec => {
  const { _inherits: inherits, ...own } = yaml.load(readFileSync(join(DEFAULTS_DIR, file), 'utf-8')) as Rec;
  const parents = (Array.isArray(inherits) ? inherits : inherits ? [inherits] : []).map((name) => loadDefaults(String(name)));
  return [...parents, own].reduce(deepMerge, {});
};

const PIPELINE_DEFAULTS = loadDefaults('pattern-2.yaml');
const BLUEPRINT_DEFAULTS = loadDefaults('pattern-1.yaml');

/** The defaults with some sections changed, the way a profile overrides them. */
const profile = (over: Rec, defaults: Rec = PIPELINE_DEFAULTS): Rec => deepMerge(structuredClone(defaults), over);

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });
const say = (text: WorkflowText | undefined): string | undefined => text?.(intl);
const nodeOf = (graph: WorkflowGraph, id: string): WorkflowNode => {
  const node = graph.nodes.find((candidate) => candidate.id === id);
  if (!node) throw new Error(`no node ${id}`);
  return node;
};
const details = (graph: WorkflowGraph, id: string): string[] => nodeOf(graph, id).details.map((line) => line(intl));
const notes = (graph: WorkflowGraph): string[] => graph.notDrawn.map((note) => note(intl));
const edgesOf = (graph: WorkflowGraph, kind: string): [string, string][] =>
  graph.edges.filter((edge) => edge.kind === kind).map((edge) => [edge.from, edge.to]);
const edge = (graph: WorkflowGraph, from: string, to: string) =>
  graph.edges.find((candidate) => candidate.from === from && candidate.to === to);

const HOOK = (featureId: string, extra: Rec = {}): Rec => ({
  featureId,
  arn: `arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-${featureId}`,
  order: 100,
  onError: 'continue',
  enabled: true,
  ...extra,
});

const rule = (id: string, label: string, queue: string, extra: Rec = {}): Rec => ({
  id,
  label,
  enabled: true,
  conditions: [{ input: 'confidence_alert_count', path: '', aggregate: 'any', test: '> 0' }],
  actions: queue ? [{ type: 'review_queue', queue }] : [],
  reason: '',
  ...extra,
});

const ROUTED = profile({
  hitl: { enabled: true },
  policy_classes: [{ 'x-aws-idp-policy-type': 'invoice' }, { 'x-aws-idp-policy-type': 'receipt' }],
  routing: {
    max_consecutive_placements: 3,
    tables: [
      {
        id: 'review-routing',
        stage: 'after_policy_rule_validation',
        hit_policy: 'FIRST',
        engine: 'builtin',
        rules: [
          rule('builtin-extraction-failed', 'Extraction failed', 'default'),
          rule('builtin-confidence-alerts', 'Confidence alerts', 'default'),
          rule('builtin-missing-required', 'Missing required fields', 'default', { enabled: false }),
          rule('receipts', 'Receipts', ''),
          rule('large-invoices', 'Invoices over 10,000, no PO', 'ap-approval'),
          rule('policy-failure', 'Policy failure', 'compliance'),
        ],
        default_outcome: { actions: [], reason: '' },
      },
    ],
  },
});

describe('the default profile', () => {
  const graph = buildWorkflowGraph(PIPELINE_DEFAULTS, { showDisabled: false });

  it('runs the Pipeline mode steps in state machine order, without the steps it turns off', () => {
    // No policies, so policy rule validation is off; hitl.enabled is off, so Review Routing is.
    expect(PIPELINE_DEFAULTS.policy_classes ?? []).toEqual([]);
    expect((PIPELINE_DEFAULTS.hitl as Rec).enabled).toBe(false);
    expect(graph.mode).toBe('pipeline');
    expect(graph.main).toEqual(['upload', 'ocr', 'classification', 'extraction', 'assessment', 'summarization', 'evaluation', 'complete']);
    expect(graph.section).toEqual(['extraction', 'assessment']);
    expect(edgesOf(graph, 'flow')).toEqual(graph.main.slice(1).map((to, index) => [graph.main[index], to]));
    expect(graph.columns).toEqual([]);
    expect(graph.queues).toEqual([]);
    expect(graph.review).toBeNull();
    expect(graph.notDrawn).toEqual([]);
  });

  it('shows the main setting of each step from the profile', () => {
    const ocr = PIPELINE_DEFAULTS.ocr as Rec;
    const features = (ocr.features as Rec[]).map((feature) => feature.name).join(', ');
    expect(details(graph, 'ocr')).toEqual(['Textract', features]);
    const llm = ((PIPELINE_DEFAULTS.classification as Rec).combined as Rec).llm as Rec;
    expect(details(graph, 'classification')).toEqual([shortModelId(String(llm.model)), 'Page by page']);
    expect(details(graph, 'extraction')).toEqual([shortModelId(String((PIPELINE_DEFAULTS.extraction as Rec).model))]);
    const confidence = (PIPELINE_DEFAULTS.extraction as Rec).confidence as Rec;
    expect(details(graph, 'assessment')).toEqual([shortModelId(String(confidence.model))]);
    expect(details(graph, 'summarization')).toEqual([shortModelId(String((PIPELINE_DEFAULTS.summarization as Rec).model))]);
    expect(say(nodeOf(graph, 'ocr').title)).toBe('OCR');
  });

  it('opens each step in its section of Processing Settings', () => {
    expect(nodeOf(graph, 'ocr').target).toEqual({ kind: 'settings', section: 'ocr' });
    expect(nodeOf(graph, 'assessment').target).toEqual({ kind: 'settings', section: 'extraction' });
    expect(nodeOf(graph, 'evaluation').target).toEqual({ kind: 'settings', section: 'evaluation' });
    expect(nodeOf(graph, 'upload').target).toBeUndefined();
  });

  it('with disabled items, keeps policy rule validation and Review Routing in place, disabled', () => {
    const all = buildWorkflowGraph(PIPELINE_DEFAULTS, { showDisabled: true });
    expect(all.main).toEqual([
      'upload',
      'ocr',
      'classification',
      'extraction',
      'assessment',
      'policy_rule_validation',
      'review_routing',
      'summarization',
      'evaluation',
      'complete',
    ]);
    expect(nodeOf(all, 'policy_rule_validation').disabled).toBe(true);
    expect(details(all, 'review_routing')).toEqual(['Disabled']);
    // The built-in routing rules send to the Default queue, and so does their review.
    expect(all.queues).toEqual(['queue:default']);
    expect(nodeOf(all, 'queue:default').disabled).toBe(true);
    expect(all.review).not.toBeNull();
    expect(all.edges.filter((candidate) => candidate.kind === 'review').every((candidate) => candidate.disabled)).toBe(true);
  });
});

describe('a profile with summarization off', () => {
  const off = profile({ summarization: { enabled: false, postHook: [HOOK('archive')] } });

  it('leaves summarization out, and keeps the hook after it, which still runs', () => {
    const graph = buildWorkflowGraph(off, { showDisabled: false });
    expect(graph.main).not.toContain('summarization');
    expect(graph.main.slice(-4)).toEqual(['assessment', 'hook:summarization:0', 'evaluation', 'complete']);
    expect(edge(graph, 'assessment', 'hook:summarization:0')).toBeDefined();
  });

  it('shows summarization in its place, disabled, with Show disabled', () => {
    const graph = buildWorkflowGraph(off, { showDisabled: true });
    const at = graph.main.indexOf('summarization');
    expect(graph.main.slice(at - 1, at + 3)).toEqual(['review_routing', 'summarization', 'hook:summarization:0', 'evaluation']);
    expect(nodeOf(graph, 'summarization').disabled).toBe(true);
    expect(details(graph, 'summarization')).toEqual(['Disabled']);
    expect(edge(graph, 'summarization', 'hook:summarization:0')?.kind).toBe('flow');
  });

  it.each([['false'], ['off'], [0]])('reads a switch stored as %j as off', (value) => {
    const graph = buildWorkflowGraph(profile({ summarization: { enabled: value } }), { showDisabled: false });
    expect(graph.main).not.toContain('summarization');
  });
});

describe('pipeline hooks', () => {
  const hooked = profile({
    preprocessing: { enabled: true, arn: HOOK('pii-redact').arn, featureId: 'pii-redact' },
    ocr: { postHook: [HOOK('late', { order: 200 }), HOOK('early', { order: 50 }), HOOK('switched-off', { enabled: false })] },
    extraction: { postHook: [HOOK('pii-mask')] },
    rule_validation: { postHook: [HOOK('audit')] },
    postprocessing: { enabled: true, arn: HOOK('deliver').arn, featureId: 'deliver' },
  });

  it('sit where they run: preprocessing first, a post-step list after its step in order, postprocessing last', () => {
    const graph = buildWorkflowGraph(hooked, { showDisabled: false });
    expect(graph.main.slice(0, 6)).toEqual(['upload', 'hook:preprocessing', 'ocr', 'hook:ocr:1', 'hook:ocr:0', 'classification']);
    expect(graph.main.slice(-2)).toEqual(['hook:postprocessing', 'complete']);
    expect(details(graph, 'hook:ocr:1')).toEqual(['early']);
    expect(say(nodeOf(graph, 'hook:preprocessing').title)).toBe('Preprocessing hook');
    expect(nodeOf(graph, 'hook:ocr:0').target).toEqual({ kind: 'settings', section: 'ocr' });
  });

  it('at the same order run by feature id, compared by code point as the dispatcher sorts', () => {
    const tied = profile({ ocr: { postHook: [HOOK('b-hook', { order: 50 }), HOOK('B-hook', { order: 50 })] } });
    const graph = buildWorkflowGraph(tied, { showDisabled: false });
    const ocr = graph.main.indexOf('ocr');

    expect(graph.main.slice(ocr + 1, ocr + 3)).toEqual(['hook:ocr:1', 'hook:ocr:0']);
  });

  it('run inside the section box between extraction and assessment', () => {
    const graph = buildWorkflowGraph(hooked, { showDisabled: false });
    expect(graph.section).toEqual(['extraction', 'hook:extraction:0', 'assessment']);
  });

  it('after a step that is off still run: the policy rule validation hook stays', () => {
    const graph = buildWorkflowGraph(hooked, { showDisabled: false });
    expect(graph.main).not.toContain('policy_rule_validation');
    expect(graph.main).toContain('hook:rule_validation:0');
  });

  it('leave out a hook that is off until Show disabled, and draw no empty hook point', () => {
    expect(buildWorkflowGraph(hooked, { showDisabled: false }).main).not.toContain('hook:ocr:2');
    const graph = buildWorkflowGraph(hooked, { showDisabled: true });
    expect(nodeOf(graph, 'hook:ocr:2').disabled).toBe(true);
    // The defaults hold a preprocessing section with no Lambda function: no hook at all.
    expect(buildWorkflowGraph(PIPELINE_DEFAULTS, { showDisabled: true }).main).not.toContain('hook:preprocessing');
  });
});

describe('routing rules to queues', () => {
  const graph = buildWorkflowGraph(ROUTED, { showDisabled: false });

  it('draws Review Routing as a decision with the hold conditions, the rules in table order and the default outcome', () => {
    expect(graph.main).toContain('policy_rule_validation');
    expect(graph.main.slice(graph.main.indexOf('policy_rule_validation'), graph.main.indexOf('policy_rule_validation') + 3)).toEqual([
      'policy_rule_validation',
      'review_routing',
      'summarization',
    ]);
    expect(details(graph, 'policy_rule_validation')).toEqual(['2 policies']);
    expect(details(graph, 'review_routing')).toEqual(['First match decides', 'At most 3 placements in a row']);
    expect(graph.columns).toEqual([
      {
        decision: 'review_routing',
        rows: [
          'hold:review-routing',
          'rule:review-routing:0',
          'rule:review-routing:1',
          'rule:review-routing:3',
          'rule:review-routing:4',
          'rule:review-routing:5',
          'default:review-routing',
        ],
      },
    ]);
    expect(say(nodeOf(graph, 'rule:review-routing:4').title)).toBe('5 · Invoices over 10,000, no PO');
    expect(say(nodeOf(graph, 'rule:review-routing:4').outcome)).toBe('→ ap-approval');
    expect(say(nodeOf(graph, 'rule:review-routing:3').outcome)).toBe('→ No review');
    expect(say(nodeOf(graph, 'default:review-routing').outcome)).toBe('→ No review');
    expect(details(graph, 'rule:review-routing:0')).toEqual(['Confidence alert count > 0']);
    expect(say(edge(graph, 'review_routing', 'summarization')?.label)).toBe('No review');
    expect(say(edge(graph, 'hold:review-routing', 'rule:review-routing:0')?.label)).toBe('met');
    expect(say(edge(graph, 'rule:review-routing:0', 'rule:review-routing:1')?.label)).toBe('no match');
  });

  it('sends each rule to its queue, and draws each queue once', () => {
    expect(graph.queues).toEqual(['queue:default', 'queue:ap-approval', 'queue:compliance']);
    expect(edgesOf(graph, 'queue')).toEqual([
      ['rule:review-routing:0', 'queue:default'],
      ['rule:review-routing:1', 'queue:default'],
      ['rule:review-routing:4', 'queue:ap-approval'],
      ['rule:review-routing:5', 'queue:compliance'],
    ]);
  });

  it('draws the review: Complete runs policy rules and routing again, send back runs from classification, Reject ends', () => {
    expect(graph.review).toEqual({ reviewer: 'reviewer', apply: 'apply_review_changes', rejected: 'rejected' });
    expect(edgesOf(graph, 'review')).toEqual([
      ['queue:default', 'reviewer'],
      ['queue:ap-approval', 'reviewer'],
      ['queue:compliance', 'reviewer'],
      ['reviewer', 'apply_review_changes'],
      ['reviewer', 'rejected'],
    ]);
    expect(edgesOf(graph, 'loop')).toEqual([
      ['apply_review_changes', 'policy_rule_validation'],
      ['reviewer', 'classification'],
    ]);
    expect(say(edge(graph, 'reviewer', 'apply_review_changes')?.label)).toBe('Complete');
    expect(say(edge(graph, 'reviewer', 'classification')?.label)).toBe('Send back: processed again from classification');
  });

  it('opens a rule on the Routing Rules tab, and the hold conditions in Processing Settings', () => {
    expect(nodeOf(graph, 'rule:review-routing:4').target).toEqual({ kind: 'routing', tableId: 'review-routing', ruleId: 'large-invoices' });
    expect(nodeOf(graph, 'review_routing').target).toEqual({ kind: 'routing', tableId: 'review-routing' });
    expect(nodeOf(graph, 'hold:review-routing').target).toEqual({ kind: 'settings', section: 'hitl' });
  });

  it('shows a disabled rule in its place with Show disabled, and its queue edge dashed', () => {
    const all = buildWorkflowGraph(ROUTED, { showDisabled: true });
    expect(all.columns[0].rows).toContain('rule:review-routing:2');
    expect(details(all, 'rule:review-routing:2')).toEqual(['Disabled']);
    expect(edge(all, 'rule:review-routing:2', 'queue:default')?.disabled).toBe(true);
    expect(nodeOf(all, 'queue:default').disabled).toBe(false);
  });

  it('goes back after a review to the next drawn step when policy rule validation is off', () => {
    const noPolicies = buildWorkflowGraph({ ...ROUTED, policy_classes: [] }, { showDisabled: false });
    expect(edgesOf(noPolicies, 'loop')[0]).toEqual(['apply_review_changes', 'review_routing']);
  });
});

describe('Blueprint mode', () => {
  const blueprint = profile(
    {
      blueprint_service: 'textract-insights',
      hitl: { enabled: true },
      ocr: { postHook: [HOOK('pii-mask')] },
      routing: (ROUTED as Rec).routing,
    },
    BLUEPRINT_DEFAULTS,
  );
  const graph = buildWorkflowGraph(blueprint, { showDisabled: false });

  it('runs the blueprint step, then the shared tail', () => {
    expect(BLUEPRINT_DEFAULTS.use_aws_blueprints).toBe(true);
    expect(graph.mode).toBe('blueprint');
    expect(graph.main).toEqual(['upload', 'blueprint', 'review_routing', 'summarization', 'evaluation', 'complete']);
    expect(graph.section).toEqual([]);
    expect(say(nodeOf(graph, 'blueprint').title)).toBe('Amazon Textract Insights');
    expect(nodeOf(graph, 'blueprint').target).toEqual({ kind: 'settings', section: null });
  });

  it('sends a document back to the beginning, and lists the hook it never runs', () => {
    expect(say(edge(graph, 'reviewer', 'blueprint')?.label)).toBe('Send back: processed again from the beginning');
    expect(graph.notDrawn.map(say)).toEqual(['pii-mask follows OCR, a step Blueprint mode does not have, so it does not run.']);
  });
});

describe('routing tables at other stages', () => {
  const staged = profile({
    hitl: { enabled: true },
    policy_classes: [{ 'x-aws-idp-policy-type': 'invoice' }],
    rule_validation: { postHook: [HOOK('audit', { order: 100 })] },
    routing: {
      tables: [
        null,
        5,
        'not a table',
        {
          id: 'ocr-quality',
          label: 'OCR quality',
          stage: 'post_ocr',
          rules: [
            {
              id: 'poor-scan',
              label: 'Poor scan',
              conditions: [{ input: 'hook_result', path: 'ocr-quality.score', test: '< 0.5' }],
              actions: [{ type: 'run_from', start_at: 'classification', profile: 'invoices-careful' }],
              someFieldFromLater: { nested: true },
            },
            {
              id: 'bigger-model',
              label: 'Bigger model',
              conditions: [],
              actions: [{ type: 'run_from', start_at: 'assessment', overrides: { 'extraction.model': 'x' } }],
            },
            { id: 'tune', label: 'Tune', conditions: [], actions: [{ type: 'override', overrides: { 'summarization.enabled': false } }] },
            { id: 'future', label: 'Future', conditions: [], actions: [{ type: 'skip_hook' }] },
          ],
          default_outcome: { actions: [] },
        },
        { id: 'policy-gate', stage: 'post_rule_validation', order: 50, rules: [], default_outcome: { actions: [] } },
        { id: 'paused', stage: 'post_classification', enabled: false, rules: [] },
        { id: 'later', stage: 'post_review', rules: [] },
        (ROUTED.routing as { tables: Rec[] }).tables[0],
      ],
    },
    extraction: { confidence: { mode: 'off' } },
  });
  const graph = buildWorkflowGraph(staged, { showDisabled: false });

  it('draws a table among the hooks of its step, ordered by its order', () => {
    expect(graph.main.slice(graph.main.indexOf('ocr'), graph.main.indexOf('ocr') + 3)).toEqual([
      'ocr',
      'table:ocr-quality',
      'classification',
    ]);
    const policy = graph.main.indexOf('policy_rule_validation');
    expect(graph.main.slice(policy, policy + 4)).toEqual([
      'policy_rule_validation',
      'table:policy-gate',
      'hook:rule_validation:0',
      'review_routing',
    ]);
    expect(say(nodeOf(graph, 'table:ocr-quality').title)).toBe('OCR quality');
    expect(say(nodeOf(graph, 'table:policy-gate').title)).toBe('policy-gate');
  });

  it('draws run_from as an edge back to its start step, labelled with the profile or the overrides', () => {
    expect(say(nodeOf(graph, 'rule:ocr-quality:0').outcome)).toBe('→ Run again from Classification');
    expect(say(edge(graph, 'rule:ocr-quality:0', 'classification')?.label)).toBe('Profile invoices-careful');
    // Assessment is off here, so the run starts at the next step that is drawn.
    const bigger = graph.edges.find((candidate) => candidate.from === 'rule:ocr-quality:1' && candidate.kind === 'rerun');
    expect(bigger?.to).toBe('policy_rule_validation');
    expect(say(bigger?.label)).toBe('Overrides: extraction.model');
    expect(say(nodeOf(graph, 'rule:ocr-quality:2').outcome)).toBe('→ Override summarization.enabled');
    expect(say(nodeOf(graph, 'rule:ocr-quality:3').outcome)).toBe('→ skip_hook');
    expect(say(nodeOf(graph, 'default:ocr-quality').outcome)).toBe('→ Continue');
  });

  it('leaves out a table that is off until Show disabled, and lists a stage it does not draw', () => {
    expect(graph.main).not.toContain('table:paused');
    expect(buildWorkflowGraph(staged, { showDisabled: true }).main).toContain('table:paused');
    expect(graph.notDrawn.map(say)).toEqual(['Routing table later runs at post_review, a point this view does not draw yet.']);
  });

  it('still finds the Review Routing table among the others', () => {
    expect(graph.columns.find((column) => column.decision === 'review_routing')?.rows[1]).toBe('rule:review-routing:0');
  });
});

describe('a routing table at post_extraction', () => {
  const afterSections = (extra: Rec = {}, defaults: Rec = PIPELINE_DEFAULTS): Rec =>
    profile(
      {
        policy_classes: [{ 'x-aws-idp-policy-type': 'invoice' }],
        extraction: { postHook: [HOOK('pii-mask', { order: 500 })] },
        routing: {
          tables: [
            {
              id: 'section-check',
              label: 'Section check',
              stage: 'post_extraction',
              // `order` is ignored at this stage: the table still runs after the sections.
              order: 1,
              rules: [
                {
                  id: 'failed-sections',
                  label: 'Failed sections',
                  conditions: [{ input: 'extraction_failed_count', path: '', aggregate: 'any', test: '> 0' }],
                  actions: [
                    { type: 'run_from', start_at: 'extraction', overrides: { 'extraction.model': 'us.anthropic.claude-sonnet-5' } },
                  ],
                },
              ],
              default_outcome: { actions: [] },
            },
            { id: 'second-check', stage: 'post_extraction', rules: [], default_outcome: { actions: [] } },
          ],
        },
        ...extra,
      },
      defaults,
    );

  it('runs once for the document: after the section box, before policy rule validation, in table order', () => {
    const graph = buildWorkflowGraph(afterSections(), { showDisabled: false });
    expect(graph.main).toEqual([
      'upload',
      'ocr',
      'classification',
      'extraction',
      'hook:extraction:0',
      'assessment',
      'table:section-check',
      'table:second-check',
      'policy_rule_validation',
      'summarization',
      'evaluation',
      'complete',
    ]);
    expect(graph.section).toEqual(['extraction', 'hook:extraction:0', 'assessment']);
    expect(graph.columns.map((column) => column.decision)).toEqual(['table:section-check', 'table:second-check']);
    expect(say(nodeOf(graph, 'table:section-check').title)).toBe('Section check');
    expect(nodeOf(graph, 'table:section-check').target).toEqual({ kind: 'routing', tableId: 'section-check' });
    expect(graph.notDrawn).toEqual([]);
  });

  it('draws run_from as an edge back to its start step, labelled with the overrides', () => {
    const graph = buildWorkflowGraph(afterSections(), { showDisabled: false });
    const rerun = graph.edges.find((candidate) => candidate.kind === 'rerun' && candidate.from === 'rule:section-check:0');
    expect(rerun?.to).toBe('extraction');
    expect(say(rerun?.label)).toBe('Overrides: extraction.model');
    expect(say(nodeOf(graph, 'rule:section-check:0').outcome)).toBe('→ Run again from Extraction');
  });

  it('follows the section box when assessment is off, and assessment when it is shown disabled', () => {
    const off = afterSections({ extraction: { postHook: [], confidence: { mode: 'off' } } });
    const hidden = buildWorkflowGraph(off, { showDisabled: false });
    expect(hidden.main.slice(3, 6)).toEqual(['extraction', 'table:section-check', 'table:second-check']);
    expect(hidden.section).toEqual(['extraction']);
    const shown = buildWorkflowGraph(off, { showDisabled: true });
    expect(shown.main.slice(3, 6)).toEqual(['extraction', 'assessment', 'table:section-check']);
    expect(shown.section).toEqual(['extraction', 'assessment']);
  });

  it('is not drawn in Blueprint mode, and is listed in the note', () => {
    const graph = buildWorkflowGraph(afterSections({}, BLUEPRINT_DEFAULTS), { showDisabled: true });
    expect(graph.main).not.toContain('table:section-check');
    expect(graph.notDrawn.map(say)).toEqual([
      'pii-mask follows Extraction, a step Blueprint mode does not have, so it does not run.',
      'section-check follows Extraction, a step Blueprint mode does not have, so it does not run.',
      'second-check follows Extraction, a step Blueprint mode does not have, so it does not run.',
    ]);
  });
});

describe('a profile with no table at the Review Routing step', () => {
  // Its one table, review-routing, was moved to OCR; the step then runs the built-in rules.
  const MOVED = profile({
    hitl: { enabled: true },
    routing: {
      tables: [
        {
          id: 'review-routing',
          stage: 'post_ocr',
          rules: [
            rule('poor-scan', 'Poor scan', '', { actions: [{ type: 'run_from', start_at: 'classification', profile: 'plain-text' }] }),
          ],
          default_outcome: { actions: [] },
        },
      ],
    },
  });
  const graph = buildWorkflowGraph(MOVED, { showDisabled: false });
  const columnOf = (decision: string) => graph.columns.find((column) => column.decision === decision)?.rows;

  it("keeps the moved table's rows in its own column, apart from those of the Review Routing step", () => {
    expect(columnOf('table:review-routing')).toEqual(['rule:review-routing:0', 'default:review-routing']);
    const atReviewRouting = columnOf('review_routing') ?? [];
    expect(atReviewRouting.filter((row) => columnOf('table:review-routing')?.includes(row))).toEqual([]);
    expect(new Set(graph.nodes.map((node) => node.id)).size).toBe(graph.nodes.length);
  });

  it('draws the built-in routing rules at the Review Routing step, which runs them there', () => {
    const [hold, ...rows] = columnOf('review_routing') ?? [];

    expect(hold).toMatch(/^hold:/);
    expect(rows.map((row) => say(nodeOf(graph, row).title))).toEqual([
      '1 · Failed extractions',
      '2 · Confidence alerts',
      '3 · Missing required fields',
      'Default outcome',
    ]);
    expect(say(nodeOf(graph, rows[0]).outcome)).toBe('→ default');
    expect(edgesOf(graph, 'queue')).toEqual(rows.slice(0, 3).map((row) => [row, 'queue:default']));
  });

  it('draws the built-in routing rules of a table that names none, and none for an emptied one', () => {
    const rowsWith = (table: Rec): number =>
      buildWorkflowGraph(profile({ hitl: { enabled: true }, routing: { tables: [{ id: 'mine', ...table }] } }), {
        showDisabled: false,
      })
        .columns.find((column) => column.decision === 'review_routing')!
        .rows.filter((row) => row.startsWith('rule:')).length;

    expect(rowsWith({})).toBe(3);
    expect(rowsWith({ rules: [] })).toBe(0);
  });

  it('keeps the rows of a table whose id is the key the Review Routing step uses', () => {
    const named = buildWorkflowGraph(
      profile({
        hitl: { enabled: true },
        routing: { tables: [{ id: 'built-in', stage: 'post_ocr', rules: [], default_outcome: { actions: [] } }] },
      }),
      { showDisabled: false },
    );

    const ocrRows = named.columns.find((column) => column.decision === 'table:built-in')?.rows ?? [];
    const routingRows = named.columns.find((column) => column.decision === 'review_routing')?.rows ?? [];
    expect(ocrRows).toEqual(['default:built-in']);
    expect(routingRows.some((row) => ocrRows.includes(row))).toBe(false);
  });
});

describe('a configuration it cannot fully read', () => {
  it.each([[null], [undefined], [{}], [{ routing: 'x', ocr: 5, classification: [], summarization: { postHook: 'x' } }]])(
    'still draws the main line from %j',
    (config) => {
      const graph = buildWorkflowGraph(config, { showDisabled: true });
      expect(graph.main[0]).toBe('upload');
      expect(graph.main.at(-1)).toBe('complete');
      expect(graph.main).toContain('classification');
    },
  );
});

describe('shortModelId', () => {
  it.each([
    ['us.anthropic.claude-sonnet-5', 'claude-sonnet-5'],
    ['global.anthropic.claude-sonnet-5:1m', 'claude-sonnet-5:1m'],
    ['us.amazon.nova-2-lite-v1:0', 'nova-2-lite-v1:0'],
    ['amazon.titan-embed-text-v2:0', 'titan-embed-text-v2:0'],
    ['LambdaHook', 'LambdaHook'],
    [
      'arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc',
      'arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/abc',
    ],
  ])('%s is %s', (id, expected) => {
    expect(shortModelId(id)).toBe(expected);
  });
});

describe('a routing rule that overrides settings', () => {
  const overriding = (tables: Rec[], extra: Rec = {}): Rec =>
    profile({
      routing: { tables: [...tables, (ROUTED.routing as { tables: Rec[] }).tables[0]] },
      ...extra,
    });
  const escalate = (stage: string, overrides: Rec, more: Rec = {}): Rec => ({
    id: 'escalate',
    label: 'Escalate',
    stage,
    rules: [{ id: 'long', label: 'Long', conditions: [{ input: 'page_count', test: '> 20' }], actions: [{ type: 'override', overrides }] }],
    default_outcome: { actions: [] },
    ...more,
  });

  it('names the settings it changes and points at the steps that use them', () => {
    const graph = buildWorkflowGraph(
      overriding([
        escalate('post_classification', { 'extraction.model': 'm', 'extraction.confidence.model': 'n', 'summarization.enabled': false }),
      ]),
      { showDisabled: true },
    );

    expect(say(nodeOf(graph, 'rule:escalate:0').outcome)).toBe(
      '→ Override extraction.model, extraction.confidence.model, summarization.enabled',
    );
    expect(edgesOf(graph, 'override')).toEqual([
      ['rule:escalate:0', 'extraction'],
      ['rule:escalate:0', 'assessment'],
      ['rule:escalate:0', 'summarization'],
    ]);
    expect(edge(graph, 'rule:escalate:0', 'extraction')?.label).toBeUndefined();
  });

  it('turns summarization off from policy rule validation', () => {
    const graph = buildWorkflowGraph(overriding([escalate('post_rule_validation', { 'summarization.enabled': false })]), {
      showDisabled: false,
    });

    expect(edgesOf(graph, 'override')).toEqual([['rule:escalate:0', 'summarization']]);
  });

  it('draws the default outcome the same way', () => {
    const table = escalate(
      'post_extraction',
      {},
      { rules: [], default_outcome: { actions: [{ type: 'override', overrides: { 'summarization.model': 'm' } }] } },
    );
    const graph = buildWorkflowGraph(overriding([table]), { showDisabled: false });

    expect(edgesOf(graph, 'override')).toEqual([['default:escalate', 'summarization']]);
  });

  it('points at no step that has run, is not drawn, or has no setting it names', () => {
    const graph = buildWorkflowGraph(
      overriding([escalate('post_extraction', { 'extraction.model': 'm', 'ocr.backend': 'x' })], { summarization: { enabled: false } }),
      { showDisabled: false },
    );

    expect(edgesOf(graph, 'override')).toEqual([]);
  });

  it('marks the edge off with the step it points at, when disabled items are shown', () => {
    const graph = buildWorkflowGraph(
      overriding([escalate('post_ocr', { 'summarization.model': 'm' })], { summarization: { enabled: false } }),
      { showDisabled: true },
    );

    expect(edge(graph, 'rule:escalate:0', 'summarization')?.disabled).toBe(true);
  });

  it('points at no step that has run', () => {
    const graph = buildWorkflowGraph(overriding([escalate('post_extraction', { 'extraction.model': 'm', 'summarization.model': 'n' })]), {
      showDisabled: true,
    });

    expect(graph.main).toContain('extraction');
    expect(edgesOf(graph, 'override')).toEqual([['rule:escalate:0', 'summarization']]);
    expect(notes(graph)).toEqual([]);
  });

  it.each<[string, Rec, string]>([
    [
      'the combined model under split_then_classify',
      { classification: { strategy: 'split_then_classify' } },
      'classification.combined.llm.model',
    ],
    ['the confidence model with confidence off', { extraction: { confidence: { mode: 'off' } } }, 'extraction.confidence.model'],
    [
      'the confidence model when a decision model scores',
      { extraction: { confidence: { method: 'decision_model' } } },
      'extraction.confidence.model',
    ],
    ['the summarization model with summarization off', { summarization: { enabled: false } }, 'summarization.model'],
  ])('does not point at a step for a setting this profile does not use, and says so: %s', (_case, extra, key) => {
    const config = overriding([escalate('post_ocr', { [key]: 'm', 'extraction.model': 'n' })], extra);
    const graph = buildWorkflowGraph(config, { showDisabled: false });

    expect(edgesOf(graph, 'override')).toEqual([['rule:escalate:0', 'extraction']]);
    expect(notes(graph)).toEqual([`Escalate, Long: overriding ${key} changes nothing, because this profile does not use it.`]);
    const all = buildWorkflowGraph(config, { showDisabled: true }).edges.filter((entry) => entry.kind === 'override');
    expect(all.map((entry) => entry.disabled)).toEqual([true, false]);
  });

  it('draws summarization on when an override turns it on in a profile that has it off', () => {
    const off = { summarization: { enabled: false, model: 'us.vendor.small-v1:0' } };
    const on = escalate('post_rule_validation', { 'summarization.enabled': true, 'summarization.model': 'm' });
    const graph = buildWorkflowGraph(overriding([on], off), { showDisabled: false });

    expect(nodeOf(graph, 'summarization').disabled).toBe(false);
    expect(details(graph, 'summarization')).toEqual(['small-v1:0', 'Only when a rule turns it on']);
    expect(edge(graph, 'rule:escalate:0', 'summarization')?.disabled).toBe(false);
    expect(notes(graph)).toEqual([]);

    // A routing rule that is off turns nothing on.
    const idle = { ...on, enabled: false };
    expect(buildWorkflowGraph(overriding([idle], off), { showDisabled: false }).main).not.toContain('summarization');
  });

  it('draws summarization on when the run a routing rule starts again has it on', () => {
    const again = (more: Rec): WorkflowGraph =>
      buildWorkflowGraph(
        overriding(
          [
            escalate(
              'post_ocr',
              {},
              {
                rules: [
                  {
                    id: 'again',
                    conditions: [],
                    actions: [{ type: 'run_from', start_at: 'classification', overrides: { 'summarization.enabled': true }, ...more }],
                  },
                ],
              },
            ),
          ],
          { summarization: { enabled: false } },
        ),
        { showDisabled: false },
      );

    expect(again({}).main).toContain('summarization');
    // Under another profile, it is that profile's drawing that has it.
    expect(again({ profile: 'careful' }).main).not.toContain('summarization');
  });

  it('counts summarization on for a table whose override merges with the one that turns it on', () => {
    const on = { ...escalate('post_rule_validation', { 'summarization.enabled': true }), id: 'on' };
    const model = escalate('post_ocr', { 'summarization.model': 'm' });
    const graph = buildWorkflowGraph(overriding([model, on], { summarization: { enabled: false } }), { showDisabled: false });

    expect(edgesOf(graph, 'override')).toEqual([
      ['rule:escalate:0', 'summarization'],
      ['rule:on:0', 'summarization'],
    ]);
  });

  it('draws none from the Review Routing step, which takes no override', () => {
    const graph = buildWorkflowGraph(
      profile({
        hitl: { enabled: true },
        routing: {
          tables: [
            {
              id: 'review-routing',
              rules: [{ id: 'cheaper', conditions: [], actions: [{ type: 'override', overrides: { 'summarization.enabled': false } }] }],
            },
          ],
        },
      }),
      { showDisabled: false },
    );

    expect(nodeOf(graph, 'rule:review-routing:0').disabled).toBe(false);
    expect(edgesOf(graph, 'override')).toEqual([]);
  });
});
