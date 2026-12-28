// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The `useUserRole` flag each configuration write action is gated on admits exactly the
 * groups the server admits for every operation the action calls. For a user in each app
 * group, the real hook reads a session carrying that group, and its flag must equal
 * "every operation admits the group" as scripts/api_rbac_expectations.yaml states it.
 * Whether each control reads its flag is the component tests' question
 * (ConfigurationProfilesPage.roles, ConfigurationLayout.bdaSyncRoles,
 * SchemaInspector.ruleJsonRoles).
 */

import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ALL_APP_GROUPS, groupsAdmittedByAll, sessionInGroups } from '../../../test-utils/rbac-expectations';
import { CONFIGURATION_ACTIONS, type ConfigurationActionId } from './configuration-actions';

const fetchSharedAuthSession = vi.fn();
const graphql = vi.fn();
vi.mock('../../../api/auth-session', () => ({
  fetchSharedAuthSession: (...args: unknown[]) => fetchSharedAuthSession(...args),
}));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: (...args: unknown[]) => graphql(...args) }),
}));

import useUserRole, { resetSharedProfileScope } from '../../../hooks/use-user-role';

const ACTIONS = Object.keys(CONFIGURATION_ACTIONS) as ConfigurationActionId[];

const roleOf = async (groups: string[]) => {
  fetchSharedAuthSession.mockResolvedValue(sessionInGroups(groups));
  const { result } = renderHook(() => useUserRole());
  await waitFor(() => expect(result.current.loading).toBe(false));
  return result.current;
};

beforeEach(() => {
  fetchSharedAuthSession.mockReset();
  graphql.mockReset().mockResolvedValue({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } });
  resetSharedProfileScope();
});

describe('the configuration write actions are gated on flags that mirror the server RBAC', () => {
  it('names the four actions the configuration pages gate', () => {
    expect([...ACTIONS].sort()).toEqual(['activate', 'bda-sync', 'delete', 'generate-rule-json']);
  });

  it('has, for each action, some group admitted and some group refused', () => {
    // An action no group (or every group) may perform would let the per-group cases pass without discriminating.
    ACTIONS.forEach((action) => {
      const admitted = groupsAdmittedByAll(CONFIGURATION_ACTIONS[action].operations);
      expect(admitted.length).toBeGreaterThan(0);
      expect(admitted.length).toBeLessThan(ALL_APP_GROUPS.length);
    });
  });

  describe.each(ALL_APP_GROUPS)('a user in the %s group', (group) => {
    it.each(ACTIONS)(
      'holds the flag %s is gated on exactly when the server admits the group for every operation it calls',
      async (action) => {
        const role = await roleOf([group]);
        const { flag, operations } = CONFIGURATION_ACTIONS[action];
        expect(role[flag]).toBe(groupsAdmittedByAll(operations).includes(group));
      },
    );
  });

  it('holds none of the flags for a signed-in user in no app group', async () => {
    const role = await roleOf([]);
    ACTIONS.forEach((action) => expect(role[CONFIGURATION_ACTIONS[action].flag]).toBe(false));
  });
});
