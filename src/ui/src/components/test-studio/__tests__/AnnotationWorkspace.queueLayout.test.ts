// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Test Studio queue page as an Annotator works it: three document filters (opening
 * on Not assigned), the
 * progress bar on its own, every key metric in one grid, and claiming several
 * documents at once. Checked against the component source, as the neighbouring
 * AnnotationWorkspace suites are.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const SOURCE = readFileSync(join(__dirname, '..', 'AnnotationWorkspace.tsx'), 'utf-8');

const between = (start: string, end: string): string => {
  const from = SOURCE.indexOf(start);
  expect(from, `missing ${start}`).toBeGreaterThanOrEqual(0);
  return SOURCE.slice(from, SOURCE.indexOf(end, from));
};

describe('document filters', () => {
  it('offers exactly All documents, Assigned and Not assigned, in that order, opening on Not assigned', () => {
    const options = between('const STATUS_FILTER_OPTIONS', '];');
    const labels = [...options.matchAll(/label: messages\.(\w+)/g)].map((m) => {
      const declared = between(`  ${m[1]}: {`, '},');
      return declared.match(/defaultMessage: '([^']+)'/)?.[1];
    });
    expect(labels).toEqual(['All documents', 'Assigned', 'Not assigned']);
    expect(SOURCE).toMatch(/const DEFAULT_STATUS_FILTER: DocStatusFilter = 'unassigned';/);
  });

  it('makes Not assigned the documents an Annotator can claim', () => {
    // The same predicate as isClaimable, so the filter never lists a row whose Claim is
    // disabled, nor hides one that could be claimed.
    expect(SOURCE).toMatch(/case 'unassigned':\s*return !isDone\(d\) && !d\.assignedTo;/);
    expect(SOURCE).toMatch(/const isClaimable = \(item: QueueItem\): boolean => !item\.assignedTo && !isDone\(item\);/);
  });

  it('opens on every document, reviewed ones included, from a ?show=reviewed link', () => {
    // A fully labelled set's "Review the set's documents" lands here (testSetReviewedHref).
    expect(SOURCE).toMatch(/searchParams\.get\('show'\) === SHOW_REVIEWED \? 'all' : DEFAULT_STATUS_FILTER/);
    expect(SOURCE).toMatch(/const showReviewed = statusFilter === 'all';/);
  });
});

describe('queue progress, key metrics and annotators', () => {
  const KEY_METRICS = '<FormattedMessage {...messages.keyMetrics} />';
  const progress = between('<QueueProgress', '/>');
  const metrics = between(KEY_METRICS, '</Container>');

  it('shows the shared Queue Progress panel on its own, counting completed documents, before Key Metrics', () => {
    expect(progress).toContain('count={completedDocs}');
    expect(progress).toContain('countLabel={PROGRESS_COUNT}');
    expect(SOURCE).toMatch(/const PROGRESS_COUNT: [^=]+= 'completed';/);
    expect(progress).not.toContain('metric(');
    expect(SOURCE.indexOf('<QueueProgress')).toBeLessThan(SOURCE.indexOf(KEY_METRICS));
  });

  it('lists the queue’s Annotators after Key Metrics, for an Admin, from the set’s eligible Annotators', () => {
    const at = SOURCE.indexOf('<QueueAnnotatorsTable');
    expect(at).toBeGreaterThan(SOURCE.indexOf(KEY_METRICS));
    expect(SOURCE).toMatch(/\{isAdmin && queue && <QueueAnnotatorsTable rows=\{annotatorRows\}/);
    expect(SOURCE).toMatch(/queueAnnotatorRows\(\s*eligibleAnnotators \?\? \[\]/);
  });

  it('lays every metric out in one grid, so later rows keep the first row’s columns', () => {
    const grids = metrics.match(/<ColumnLayout /g) ?? [];
    expect(grids).toHaveLength(1);
    for (const label of ['Status', 'Pending', 'Assigned', 'Annotators', 'Estimated label accuracy', 'Evidence']) {
      const name = SOURCE.match(new RegExp(`  (metric\\w+): \\{\\s*id: '[^']+',\\s*defaultMessage: '${label}',`))?.[1];
      expect(name, `no metric message for ${label}`).toBeDefined();
      expect(metrics).toContain(`messages.${name}`);
    }
    expect(metrics).not.toMatch(/Quality/);
  });
});

describe('claiming and assigning several documents at once', () => {
  it('lets an Annotator select only documents nobody holds', () => {
    expect(SOURCE).toMatch(/selectionType=\{isAdmin \|\| claimsWork \? 'multi' : undefined\}/);
    expect(SOURCE).toMatch(/isItemDisabled=\{isAdmin \? undefined : \(item\) => !isClaimable\(item\)\}/);
  });

  it('claims each selected document separately and reports the ones someone else took', () => {
    const handler = between('const handleBulkClaim = async', 'const openSettings');
    expect(handler).toMatch(/for \(const key of keys\) \{\s*try \{\s*await claimTestSetDocument\(testSetId, key\);/);
    expect(handler).toContain('failed.push(key)');
    expect(handler).toContain('messages.claimFailed');
    expect(between("id: 'testStudio.annotationWorkspace.claimFailed'", '},')).toContain('another Annotator took');
    expect(SOURCE).toMatch(/onClick=\{\(\) => void handleBulkClaim\(\)\}/);
  });

  it('still lets an Admin assign several selected documents to one Annotator', () => {
    expect(SOURCE).toMatch(/intl\.formatMessage\(messages\.assignToCount, \{ count: assignable\.length \}\)/);
    expect(SOURCE).toContain("defaultMessage: 'Assign to… ({count, number})'");
  });
});
