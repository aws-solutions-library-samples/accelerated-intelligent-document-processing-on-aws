// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The run list's ceiling is the server's. If they differ the list either never says a range
 * holds more runs than it shows (UI higher) or says so for a range it lists whole (UI lower).
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import { TEST_RUNS_CEILING } from '../testRunsCeiling';

const RESOLVER = readFileSync(
  join(__dirname, '..', '..', '..', '..', '..', '..', 'nested', 'api-resolvers', 'src', 'lambda', 'test_results_resolver', 'index.py'),
  'utf-8',
);

describe('the run list ceiling', () => {
  it('is the getTestRuns resolver’s ceiling', () => {
    const server = RESOLVER.match(/^_GET_TEST_RUNS_CEILING = (\d+)$/m);
    expect(server, '_GET_TEST_RUNS_CEILING not found in the resolver').not.toBeNull();
    expect(TEST_RUNS_CEILING).toBe(Number(server![1]));
  });
});
