// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** The fields of a listed user that decide whether the test-set axis applies. */
export interface TestSetScopeUser {
  persona: string;
  // Whether the user holds the Annotator role (persona or group membership). Absent when
  // listUsers could not read the group.
  isAnnotator?: boolean | null;
  allowedTestSets?: (string | null)[] | null;
}

/**
 * Whether the test-set axis applies to a user, so User Management shows and edits it.
 *
 * `persona` is the highest role a user holds, so a Reviewer who is also an Annotator
 * reads as a Reviewer while the server scopes their test-set access by
 * `allowedTestSets` (#2896). Admin and Author are never test-set scoped, so the axis
 * does not apply to them. When Annotator membership is unknown, a scope already
 * granted is shown rather than hidden. A grant left on a user known not to hold the
 * role stays hidden: it confers nothing, because the server refuses test-set access to
 * anyone outside the Annotator, Admin and Author groups.
 */
export const testSetScopeApplies = (user: TestSetScopeUser): boolean => {
  if (user.persona === 'Admin' || user.persona === 'Author') return false;
  if (user.persona === 'Annotator') return true;
  if (user.isAnnotator !== undefined && user.isAnnotator !== null) return user.isAnnotator;
  return (user.allowedTestSets ?? []).some((v) => v !== null);
};
