// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Avg Weighted Score tile reads the resolver's ``avgWeightedOverallScore``
 * before recomputing from ``weightedOverallScores`` (#2687), on the results page
 * and in the comparison. The per-document map
 * can be dropped from a run whose metrics were too large to store, while the mean
 * is kept with the headline figures. Recomputing from the map alone would show
 * N/A for such a run, under a notice that says the figure is complete.
 *
 * The two score panels key on the number of parsed scores, not on the AWSJSON
 * string: the string ``"{}"`` is truthy and ``Object.keys`` of it has length 2.
 *
 * Read from source, as TestResults.draftLabeling and .evaluationDisabled are:
 * rendering the page needs the GraphQL client, settings and several parsed
 * AWSJSON blobs. ``averageWeightedScoreOf`` itself is tested in
 * graphql/__tests__/awsjson-parsers.test.ts; this pins that both pages use it.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const SOURCE = readFileSync(join(__dirname, '..', 'TestResults.tsx'), 'utf-8');
// The comparison page and the CSV it downloads, which TestComparison.export.ts builds.
const COMPARISON = ['TestComparison.tsx', 'TestComparison.export.ts']
  .map((file) => readFileSync(join(__dirname, '..', file), 'utf-8'))
  .join('\n');
const QUERY = readFileSync(join(__dirname, '..', '..', '..', 'graphql', 'operations', 'queries', 'GetTestRun.graphql'), 'utf-8');

describe('TestResults average weighted score', () => {
  it('requests the resolver’s mean', () => {
    expect(QUERY).toMatch(/^\s*avgWeightedOverallScore$/m);
  });

  it('reads the average through averageWeightedScoreOf on the results page and in the comparison', () => {
    expect(SOURCE).toMatch(/const averageWeightedScore = averageWeightedScoreOf\(results\);/);
    expect(COMPARISON.match(/averageWeightedScoreOf\((run|testRun)\)/g)).toHaveLength(6);
    expect(COMPARISON).not.toMatch(/Object\.values\(parseWeightedOverallScoresFinite\((run|testRun)\.weightedOverallScores/);
  });

  it('shows the score panels only when a document has a parsed score', () => {
    expect(SOURCE).toMatch(
      /const scoredDocumentCount = results\.weightedOverallScores\s*\?\s*Object\.keys\(parseWeightedOverallScoresFinite\(/,
    );
    expect(SOURCE).toMatch(/\{scoredDocumentCount > 0 && \(/);
    expect(SOURCE).toMatch(/\{scoredDocumentCount > 0 && !results\.isDraftLabeling && \(/);
    expect(SOURCE).not.toMatch(/Object\.keys\(results\.weightedOverallScores\)/);
  });
});
