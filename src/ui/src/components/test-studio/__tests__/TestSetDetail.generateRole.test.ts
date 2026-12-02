// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The other two ways into the generate form follow the wizard: they are open only to
 * the groups the generator's API admits for generation, Admin and Author (`canWrite`).
 *
 * Asserted at source level, following the sibling tests in this directory: both pages
 * need the GraphQL client, settings, role and generator hooks to render. The wizard
 * is render-tested in CreateTestSetWizard.generateRole.test.tsx.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const HERE = join(__dirname, '..');
const DETAIL = readFileSync(join(HERE, 'TestSetDetail.tsx'), 'utf-8');
const TEST_SETS = readFileSync(join(HERE, 'TestSets.tsx'), 'utf-8');

describe('generating from a test set page and from a link', () => {
  it("disables the test set page's generate item for a user who cannot write, and says why", () => {
    const item = DETAIL.slice(DETAIL.indexOf("id: 'add-generate'"), DETAIL.indexOf("id: 'add-generate'") + 400);
    expect(item).toMatch(/disabled: !generatorAvailable \|\| !canWrite,/);
    expect(item).toMatch(/'Admins and Authors only'/);
  });

  it('opens the deep-linked generate form only for a user who can write', () => {
    const effect = TEST_SETS.slice(TEST_SETS.indexOf("params.get('generate') !== '1'"), TEST_SETS.indexOf("params.delete('generate')"));
    expect(effect).toMatch(/if \(canWrite\) \{[\s\S]*setShowGenerateModal\(true\);[\s\S]*\}/);
    expect(TEST_SETS).toMatch(/const \{ isAdmin, canWrite \} = useUserRole\(\);/);
  });
});
