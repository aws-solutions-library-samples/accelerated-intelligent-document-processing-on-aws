// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * How the document list resolves its processing-issue count, which the backend now
 * depends on.
 *
 * The stored `ProcessingIssueCount` is preferred whenever it is merely **non-null**
 * — not "non-zero" — so a stored `0` wins over a count derived from the sections.
 * That is the right precedence (the stored value is computed from the whole
 * document, and a list page may not carry `Sections` at all), and it is exactly why
 * the backend must not write a `0` it cannot substantiate: an end-of-execution
 * status write that re-derived the count from a Document carrying no sections
 * stamped a green 0 over a section-level issue written moments earlier.
 *
 * `ConfidenceAlertCount` beside it uses the *other* rule — non-null **and** > 0 —
 * so the two are not interchangeable and a change to one must not be copied to the
 * other by assumption. Both are pinned here.
 */

import { describe, expect, it } from 'vitest';

import mapDocumentsAttributes, { parseReviewRoutedBy } from '../map-document-attributes';

const sectionWithIssues = {
  Id: '1',
  Class: 'bank-statement',
  ProcessingIssues: [{ stage: 'extraction', severity: 'error', code: 'extraction_failed', message: 'failed' }],
};

const mapOne = (item: Record<string, unknown>) => mapDocumentsAttributes([item as never])[0] as Record<string, unknown>;

describe('processing-issue count precedence', () => {
  it('prefers a stored count over the sections', () => {
    const row = mapOne({ ObjectKey: 'd.pdf', ProcessingIssueCount: 7, Sections: [sectionWithIssues] });
    expect(row.processingIssueCount).toBe(7);
  });

  it('prefers a stored ZERO over the sections, which is why the backend must not write an unsubstantiated 0', () => {
    const row = mapOne({ ObjectKey: 'd.pdf', ProcessingIssueCount: 0, Sections: [sectionWithIssues] });
    expect(row.processingIssueCount).toBe(0);
  });

  it('derives from the sections when no count is stored', () => {
    const row = mapOne({ ObjectKey: 'd.pdf', Sections: [sectionWithIssues] });
    expect(row.processingIssueCount).toBe(1);
  });

  it('reports null, not zero, when neither a count nor sections are present', () => {
    // A document-list row carries no Sections, so a row whose index entry lacks the
    // count has nothing to measure from; the column renders a dash for it.
    expect(mapOne({ ObjectKey: 'd.pdf' }).processingIssueCount).toBeNull();
  });

  it('derives zero from an empty sections list, which is a measurement', () => {
    expect(mapOne({ ObjectKey: 'd.pdf', Sections: [] }).processingIssueCount).toBe(0);
  });
});

describe('confidence-alert count uses the other rule', () => {
  it('falls back to the sections when the stored value is zero', () => {
    const row = mapOne({
      ObjectKey: 'd.pdf',
      ConfidenceAlertCount: 0,
      Sections: [{ Id: '1', Class: 'x', ConfidenceThresholdAlerts: [{ attributeName: 'a' }] }],
    });
    expect(row.confidenceAlertCount).toBe(1);
  });

  it('prefers a stored non-zero value', () => {
    const row = mapOne({ ObjectKey: 'd.pdf', ConfidenceAlertCount: 4, Sections: [] });
    expect(row.confidenceAlertCount).toBe(4);
  });
});

describe('document-level processing issues (#597)', () => {
  it('carries the ingest warning through to the panel', () => {
    const issue = {
      stage: 'ingest',
      severity: 'warning',
      code: 'config_prefix_mapping_lookup_failed',
      message: 'The configuration prefix mappings could not be read.',
    };
    const row = mapOne({ ObjectKey: 'd.pdf', ProcessingIssues: [issue], ProcessingIssueCount: 1 });
    expect(row.documentProcessingIssues).toEqual([issue]);
    expect(row.processingIssueCount).toBe(1);
  });

  it('is an empty list for a document with none', () => {
    expect(mapOne({ ObjectKey: 'd.pdf' }).documentProcessingIssues).toEqual([]);
  });
});

describe('the review queue and the routing rule of a document', () => {
  const ROUTED = {
    tableId: 'review-routing',
    ruleId: 'claims-over-1000',
    ruleLabel: 'Claims over 1000',
    reason: 'Invoice total 1250.00 is over 1000.',
    policyFailureCount: 2,
  };

  it('maps the queue id, the queue name and the routing rule', () => {
    const mapped = mapOne({
      ObjectKey: 'a.pdf',
      ReviewQueue: 'claims',
      ReviewQueueName: 'Claims team',
      ReviewRoutedBy: JSON.stringify(ROUTED),
    });

    expect(mapped.reviewQueue).toBe('claims');
    expect(mapped.reviewQueueName).toBe('Claims team');
    expect(mapped.reviewRoutedBy).toEqual(ROUTED);
  });

  it('maps the latest review result, its reason and a reroute target, and none when absent', () => {
    const mapped = mapOne({
      ObjectKey: 'a.pdf',
      ReviewResult: 'rerouted',
      ReviewReason: 'fraud_team',
      ReviewReasonLabel: 'Reroute to Fraud team',
      ReviewTarget: 'Fraud team',
    });
    expect([mapped.reviewResult, mapped.reviewReason, mapped.reviewReasonLabel, mapped.reviewTarget]).toEqual([
      'rerouted',
      'fraud_team',
      'Reroute to Fraud team',
      'Fraud team',
    ]);
    const none = mapOne({ ObjectKey: 'a.pdf' });
    expect([none.reviewResult, none.reviewReason, none.reviewReasonLabel, none.reviewTarget]).toEqual([null, null, null, null]);
  });

  it('reads the routing rule whether the API sends it as text or as an object', () => {
    expect(mapOne({ ObjectKey: 'a.pdf', ReviewRoutedBy: ROUTED }).reviewRoutedBy).toEqual(ROUTED);
  });

  it('has none of the three for a document routing did not place', () => {
    const mapped = mapOne({ ObjectKey: 'a.pdf' });

    expect([mapped.reviewQueue, mapped.reviewQueueName, mapped.reviewRoutedBy]).toEqual([null, null, null]);
    expect(mapOne({ ObjectKey: 'a.pdf', ReviewQueue: '', ReviewQueueName: '' })).toMatchObject({
      reviewQueue: null,
      reviewQueueName: null,
    });
  });

  it('keeps an empty rule id, which is how the default outcome reads, and no label as an empty one', () => {
    expect(parseReviewRoutedBy('{"tableId":"review-routing","ruleId":"","ruleLabel":null}')).toEqual({
      tableId: 'review-routing',
      ruleId: '',
      ruleLabel: '',
      reason: '',
      policyFailureCount: 0,
    });
  });

  it('keeps the reason and the number of failed policy rules, and not the list of them', () => {
    const stored = {
      ...ROUTED,
      reason: '  Invoice total 1250.00 is over 1000.  ',
      policyFailures: [{ ruleId: 'prior_auth.coverage', policy: 'prior_auth', name: 'coverage', reason: 'Not met.', pages: [1] }],
    };

    expect(parseReviewRoutedBy(JSON.stringify(stored))).toEqual(ROUTED);
  });

  it.each([
    [{ reason: null, policyFailureCount: null }],
    [{ reason: 7, policyFailureCount: '2' }],
    [{ reason: ['text'], policyFailureCount: -1 }],
    [{}],
  ])('reads a reason and a count that are not a text and a number as none: %j', (stored) => {
    expect(parseReviewRoutedBy({ tableId: 'review-routing', ruleId: 'claims', ruleLabel: 'Claims', ...stored })).toEqual({
      tableId: 'review-routing',
      ruleId: 'claims',
      ruleLabel: 'Claims',
      reason: '',
      policyFailureCount: 0,
    });
  });

  it.each([[null], [undefined], [''], ['not json'], ['[]'], ['"text"'], ['{}'], ['{"ruleId":"x"}'], [{ tableId: 7 }], [42]])(
    'reads %j as no routing rule',
    (raw) => {
      expect(parseReviewRoutedBy(raw)).toBeNull();
    },
  );
});
