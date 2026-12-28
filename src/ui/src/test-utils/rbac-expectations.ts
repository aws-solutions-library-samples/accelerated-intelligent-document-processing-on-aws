// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The groups the API admits for an operation, read from scripts/api_rbac_expectations.yaml,
 * the single source of truth the API authorization tests use. For a UI test that asks
 * "is this control offered to exactly the roles the server admits?" without restating
 * the answer by hand.
 *
 * `ANY_GROUP` and `ANY` mean every app group; a group the server admits only for some
 * objects (`object_scoped_roles`) is left out, since a control cannot be offered to it
 * for every object. An operation the file does not hold throws rather than reading as
 * "no group", so a renamed operation fails the test instead of passing it vacuously.
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { load } from 'js-yaml';

export type AppGroup = 'Admin' | 'Author' | 'Reviewer' | 'Annotator' | 'Viewer';
export const ALL_APP_GROUPS: readonly AppGroup[] = ['Admin', 'Author', 'Reviewer', 'Annotator', 'Viewer'];

interface Expectation {
  groups: string[] | string;
  object_scoped_roles?: string[];
}

const EXPECTATIONS_PATH = join(__dirname, '..', '..', '..', '..', 'scripts', 'api_rbac_expectations.yaml');

let cache: Record<string, Expectation> | null = null;
const expectations = (): Record<string, Expectation> => {
  cache ??= (load(readFileSync(EXPECTATIONS_PATH, 'utf-8')) as { operations: Record<string, Expectation> }).operations;
  return cache;
};

/** The app groups the server admits for `operation`. */
export const admittedGroups = (operation: string): AppGroup[] => {
  const entry = expectations()[operation];
  if (!entry) throw new Error(`${operation} is not in api_rbac_expectations.yaml`);
  const groups =
    entry.groups === 'ANY_GROUP' || entry.groups === 'ANY'
      ? [...ALL_APP_GROUPS]
      : (entry.groups as string[]).filter((g): g is AppGroup => (ALL_APP_GROUPS as readonly string[]).includes(g));
  const scoped = entry.object_scoped_roles ?? [];
  return groups.filter((g) => !scoped.includes(g));
};

/** The app groups admitted by every one of `operations`. */
export const groupsAdmittedByAll = (operations: readonly string[]): AppGroup[] => {
  if (operations.length === 0) throw new Error('no operations named');
  return ALL_APP_GROUPS.filter((g) => operations.every((op) => admittedGroups(op).includes(g)));
};

/** A resolved auth session whose ID token puts the caller in exactly `groups`. */
export const sessionInGroups = (groups: readonly string[]) => ({
  tokens: { idToken: { payload: { 'cognito:groups': [...groups], sub: `user-${groups.join('-') || 'none'}` } } },
});
