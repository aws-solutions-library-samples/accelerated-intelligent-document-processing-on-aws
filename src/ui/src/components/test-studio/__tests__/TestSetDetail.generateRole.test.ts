// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A test set page's Generate synthetic documents item follows the wizard: it is open
 * only to the groups the generator's API admits for generation, Admin and Author
 * (`canWrite`).
 *
 * Asserted at source level, following the sibling tests in this directory: the page
 * needs the GraphQL client, settings, role and generator hooks to render. The wizard
 * is render-tested in CreateTestSetWizard.generateRole.test.tsx and the deep link in
 * TestSets.generateDeepLink.test.tsx.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

const HERE = join(__dirname, '..');
const DETAIL = readFileSync(join(HERE, 'TestSetDetail.tsx'), 'utf-8');

describe('generating from a test set page', () => {
  it("disables the test set page's generate item for a user who cannot write, and says why", () => {
    const item = DETAIL.slice(DETAIL.indexOf("id: 'add-generate'"), DETAIL.indexOf("id: 'add-generate'") + 400);
    expect(item).toMatch(/disabled: !generatorAvailable \|\| !canWrite,/);
    expect(item).toMatch(/disabledReason: !generatorAvailable[\s\S]*intl\.formatMessage\(messages\.generateWritersOnly\)/);
  });
});
