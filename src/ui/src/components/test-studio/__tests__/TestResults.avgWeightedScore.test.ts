// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Avg Weighted Score tile reads the resolver's ``avgWeightedOverallScore``
 * before recomputing from ``weightedOverallScores`` (#2687). The per-document map
 * can be dropped from a run whose metrics were too large to store, while the mean
 * is kept with the headline figures; recomputing first showed N/A beneath a
 * notice saying that figure is complete.
 *
 * Read from source, as TestResults.draftLabeling and .evaluationDisabled are:
 * rendering the page needs the GraphQL client, settings and several parsed
 * AWSJSON blobs.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const SOURCE = readFileSync(join(__dirname, '..', 'TestResults.tsx'), 'utf-8');
const QUERY = readFileSync(join(__dirname, '..', '..', '..', 'graphql', 'operations', 'queries', 'GetTestRun.graphql'), 'utf-8');

describe('TestResults average weighted score', () => {
  it('requests the resolver’s mean', () => {
    expect(QUERY).toMatch(/^\s*avgWeightedOverallScore$/m);
  });

  it('uses the resolver’s mean before recomputing from the per-document map', () => {
    const body = SOURCE.slice(SOURCE.indexOf('const averageWeightedScore = (() => {'));
    const supplied = body.indexOf('results.avgWeightedOverallScore');
    const recomputed = body.indexOf('results.weightedOverallScores');
    expect(supplied).toBeGreaterThan(-1);
    expect(recomputed).toBeGreaterThan(supplied);
  });
});
