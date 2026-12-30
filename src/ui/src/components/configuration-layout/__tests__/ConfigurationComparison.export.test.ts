// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** The comparison's CSV keeps its English header and "Not set" cells, whatever the screen's language. */

import { describe, expect, it } from 'vitest';
import { differencesToCsv } from '../ConfigurationComparison.export';

describe('differencesToCsv', () => {
  it('writes the English header, one column per version, and Not set for an empty cell', () => {
    const csv = differencesToCsv(['a', 'b'], [{ field: 'extraction.model', values: { a: 'm1', b: '' } }]);
    expect(csv).toBe('"Field","a","b"\n"extraction.model","m1","Not set"');
  });
});
