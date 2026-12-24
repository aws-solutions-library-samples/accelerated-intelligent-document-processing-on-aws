// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The row-key rule, read from the case table the configuration's test reads too.
 *
 * The schema editor's save check and `IDPConfig.validate_row_keys` are two
 * implementations of one rule. The cases live in one file,
 * `lib/idp_common_pkg/tests/unit/config/fixtures/row_key_rule_cases.json`, which
 * this test and `lib/idp_common_pkg/tests/unit/config/test_row_key_rule_cases.py`
 * both read, so the editor refuses exactly the cases the configuration refuses.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { validateIdpClassExtensions } from '../idpSchemaExtensions';

interface RowKeyCase {
  name: string;
  refused: boolean;
  classes: Record<string, unknown>[];
}

const { cases } = JSON.parse(
  readFileSync(resolve(__dirname, '../../../../../lib/idp_common_pkg/tests/unit/config/fixtures/row_key_rule_cases.json'), 'utf-8'),
) as { cases: RowKeyCase[] };

describe('the schema editor follows the shared row-key rule', () => {
  it.each(cases.map((c) => [c.name, c] as const))('%s', (_name, c) => {
    const errors = c.classes.flatMap((cls) => validateIdpClassExtensions(cls, c.classes));
    if (c.refused) {
      // A row-key error, as the configuration's side requires, not any error.
      const rowKey = errors.filter((e) => /row key/i.test(e.message));
      expect(rowKey.length).toBeGreaterThan(0);
    } else {
      expect(errors).toEqual([]);
    }
  });

  it('has both outcomes', () => {
    expect(new Set(cases.map((c) => c.refused))).toEqual(new Set([true, false]));
  });
});
