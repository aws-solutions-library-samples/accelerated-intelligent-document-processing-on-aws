// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * History › Review Activity for a legacy review: the records complete_section_review and
 * legacy Skip All Reviews append to HITLReviewHistory (`reviewedAt`, `reviewedBy`,
 * `reviewedByEmail`) are listed, not dropped, with the skip's reason, note and options.
 */
import { describe, expect, it } from 'vitest';
import { createIntl } from 'react-intl';

import { documentReviewHistory, mergeReviewActivity } from '../direct-edit-model';
import { entryDetailLines, eventLabel } from '../../review-queues/ReviewHistoryModal';

const intl = createIntl({ locale: 'en' });

describe('documentReviewHistory', () => {
  it("lists a finished section from complete_section_review's record", () => {
    const rows = documentReviewHistory(
      [{ sectionId: '2', reviewedBy: 'user-1', reviewedByEmail: 'r@example.com', reviewedAt: '2026-11-01T10:00:00Z' }],
      intl,
    );
    expect(rows).toEqual([
      { at: '2026-11-01T10:00:00Z', event: 'section_reviewed', actor: 'r@example.com', details: JSON.stringify({ note: 'Section 2' }) },
    ]);
    expect(eventLabel(rows[0].event)).toBe('Section review completed');
  });

  it("lists Skip All Reviews from legacy_skip's record, with its reason, note, job and resubmit choice", () => {
    const rows = documentReviewHistory(
      [
        {
          sectionId: 'ALL_SKIPPED',
          reviewedBy: 'user-1',
          reviewedByEmail: '',
          reviewedAt: '2026-11-02T10:00:00Z',
          action: 'skip_all',
          reason: 'Duplicate document',
          note: 'Sent twice',
          source: 'bulk',
          jobId: 'job-7',
          resubmitted: false,
        },
      ],
      intl,
    );
    expect(rows).toHaveLength(1);
    expect(rows[0].event).toBe('skip_all');
    expect(eventLabel('skip_all')).toBe('Review skipped (Skip All Reviews)');
    expect(rows[0].actor).toBe('user-1');
    expect(JSON.parse(rows[0].details as string)).toEqual({
      reason: 'Duplicate document',
      note: 'Sent twice · Not resubmitted for downstream processing · Job job-7',
    });
  });

  it('still reads records written with timestamp, user and action', () => {
    expect(documentReviewHistory([{ action: 'skip_all', timestamp: '2026-11-03T00:00:00Z', user: 'u@example.com' }], intl)).toEqual([
      { at: '2026-11-03T00:00:00Z', event: 'skip_all', actor: 'u@example.com', details: null },
    ]);
  });

  it('lists a reprocess that replaced a finished review: who asked, the step, and who had finished the review', () => {
    const rows = documentReviewHistory(
      [
        {
          action: 'superseded_by_reprocess',
          timestamp: '2026-11-04T09:00:00+00:00',
          user: 'author@example.com',
          requestedVia: 'api',
          runKind: 'reprocess',
          startStep: 'extraction',
          supersededStatus: 'Review Completed',
          supersededReviewBy: 'rev@example.com',
        },
      ],
      intl,
    );
    expect(rows).toEqual([
      {
        at: '2026-11-04T09:00:00+00:00',
        event: 'superseded_by_reprocess',
        actor: 'author@example.com',
        details: JSON.stringify({ note: 'The superseded review was finished by rev@example.com', start_step: 'extraction' }),
      },
    ]);
    expect(eventLabel(rows[0].event)).toBe('Finished review superseded by reprocessing');
    const lines = entryDetailLines(intl, rows[0]);
    expect(lines).toHaveLength(1);
    expect(lines[0]).toMatch(/^Start step: /);
  });

  it.each([
    ['direct_invoke', 'Requested through the SDK or the CLI'],
    ['mcp', 'Requested through the MCP server'],
  ])('says a reprocess arrived through %s', (requestedVia, note) => {
    const [row] = documentReviewHistory(
      [{ action: 'superseded_by_reprocess', timestamp: '2026-11-04T09:00:00Z', requestedVia, startStep: 'beginning' }],
      intl,
    );
    expect(row.actor).toBeNull();
    expect(JSON.parse(row.details as string)).toEqual({ note, start_step: 'beginning' });
  });

  it('drops a record with no time, or with neither an action nor a section', () => {
    expect(documentReviewHistory([{ action: 'skip_all' }, { reviewedAt: '2026-11-03T00:00:00Z' }], intl)).toEqual([]);
  });
});

describe('mergeReviewActivity', () => {
  const entry = (at: string, event: string) => ({ at, event, actor: null, details: null });

  it('orders two histories by instant, whatever the writer formatted', () => {
    const cycle = [entry('2026-10-20T09:00:00.000Z', 'claimed'), entry('2026-10-20T10:00:00.000Z', 'completed')];
    const own = [entry('2026-10-20T09:30:00+00:00', 'skip_all'), entry('2026-10-20T11:00:00+00:00', 'superseded_by_reprocess')];
    expect(mergeReviewActivity(cycle, own).map((e) => e.event)).toEqual(['claimed', 'skip_all', 'completed', 'superseded_by_reprocess']);
  });

  it('keeps the order of entries at the same instant, and puts one with no readable time first', () => {
    const merged = mergeReviewActivity([entry('2026-10-20T09:00:00Z', 'a'), entry('2026-10-20T09:00:00Z', 'b')], [entry('soon', 'c')]);
    expect(merged.map((e) => e.event)).toEqual(['c', 'a', 'b']);
  });
});
