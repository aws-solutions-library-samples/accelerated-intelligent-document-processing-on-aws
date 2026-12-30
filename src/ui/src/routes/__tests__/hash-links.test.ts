// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The hash-link builders produce the same links as before their query pieces became named
 * constants: the expected values are written out in full.
 */
import { describe, expect, it } from 'vitest';
import {
  inboxHref,
  reviewManagementHref,
  testExecutionsHref,
  testRunResultsHref,
  testSetAnnotateHref,
  testSetItemPath,
  testSetQueuePath,
  testSetReviewedHref,
} from '../constants';

describe('hash links', () => {
  it('builds the test set links with their query strings', () => {
    expect(testSetAnnotateHref('ts1')).toBe(`#${testSetQueuePath('ts1')}`);
    expect(testSetAnnotateHref('ts1', 'a b.pdf', 'queues')).toBe(`#${testSetItemPath('ts1', 'a b.pdf')}?from=queues`);
    expect(testSetAnnotateHref('ts1', 'a b.pdf')).toBe(`#${testSetItemPath('ts1', 'a b.pdf')}`);
    expect(testSetReviewedHref('ts1')).toBe(`#${testSetQueuePath('ts1')}?show=reviewed`);
  });

  it('builds the Test Studio tab links', () => {
    expect(testRunResultsHref('run 1/x')).toBe('#/test-studio?tab=results&testRunId=run%201%2Fx');
    expect(testExecutionsHref()).toBe('#/test-studio?tab=executions');
  });

  it('builds the inbox and Review Management links', () => {
    expect(inboxHref()).toBe('#/inbox');
    expect(inboxHref('preferences')).toBe('#/inbox?tab=preferences');
    expect(reviewManagementHref()).toBe('#/review-queues');
    expect(reviewManagementHref('production')).toBe('#/review-queues');
    expect(reviewManagementHref('test')).toBe('#/review-queues?view=test');
  });
});
