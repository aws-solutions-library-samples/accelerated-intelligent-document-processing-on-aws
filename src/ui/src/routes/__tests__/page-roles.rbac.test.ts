// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Each guarded page opens for exactly the groups the API serves it to. What has to hold:
 * a page's roles are the groups that every one of its operations admits in
 * scripts/api_rbac_expectations.yaml (ANY_GROUP and ANY meaning every group), in the
 * order APP_GROUPS lists them, and every operation a page names is declared there.
 */

import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { load } from 'js-yaml';
import { describe, expect, it } from 'vitest';

import { APP_GROUPS } from '../../hooks/use-user-role';
import { PAGE_ACCESS } from '../page-roles';

const expectations = (
  load(readFileSync(join(__dirname, '..', '..', '..', '..', '..', 'scripts', 'api_rbac_expectations.yaml'), 'utf-8')) as {
    operations: Record<string, { groups: string[] | string }>;
  }
).operations;

const admitted = (operation: string): string[] => {
  const entry = expectations[operation];
  if (!entry) throw new Error(`${operation} is not in api_rbac_expectations.yaml`);
  return entry.groups === 'ANY_GROUP' || entry.groups === 'ANY' ? [...APP_GROUPS] : (entry.groups as string[]);
};

describe('PAGE_ACCESS', () => {
  it.each(Object.entries(PAGE_ACCESS))('%s opens for the groups every one of its operations admits', (_page, access) => {
    expect(access.operations.length).toBeGreaterThan(0);
    const expected = APP_GROUPS.filter((g) => access.operations.every((op) => admitted(op).includes(g)));
    expect([...access.roles].sort()).toEqual([...expected].sort());
  });
});
