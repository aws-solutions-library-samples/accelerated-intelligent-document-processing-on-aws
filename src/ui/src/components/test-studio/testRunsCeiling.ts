// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The most runs the Test Studio run list loads: the newest this many in the selected range.
 *
 * The server's own ceiling, `_GET_TEST_RUNS_CEILING` in
 * `nested/api-resolvers/src/lambda/test_results_resolver/index.py`, which exists because a
 * Lambda response holds at most 6 MB. The list asks for this many and, when that many come
 * back, tells the user the range holds more. `__tests__/testRunsCeiling.test.ts` keeps the two
 * values equal.
 */
export const TEST_RUNS_CEILING = 5000;
