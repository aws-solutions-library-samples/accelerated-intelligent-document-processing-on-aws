// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * In a Z3 policy rule, Generate RuleJSON and Regenerate call generateRuleJson, so they are
 * offered only to the roles the API admits for it, and a generation the API refuses is
 * shown with words the user can act on. The inspector and the real `useUserRole` are
 * rendered for a user in each app group; the expected answer is read from
 * scripts/api_rbac_expectations.yaml.
 */

import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import { ALL_APP_GROUPS, groupsAdmittedByAll, sessionInGroups } from '../../../test-utils/rbac-expectations';
import { CONFIGURATION_ACTIONS } from '../../configuration-layout/__tests__/configuration-actions';
import { X_AWS_IDP_RULE_JSON, X_AWS_IDP_VALIDATION_ENGINE } from '../../../constants/schemaConstants';

const state = vi.hoisted(() => ({ fetchSharedAuthSession: vi.fn(), graphql: vi.fn(), generate: vi.fn() }));

vi.mock('../../../api/auth-session', () => ({ fetchSharedAuthSession: (...args: unknown[]) => state.fetchSharedAuthSession(...args) }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...args: unknown[]) => state.graphql(...args) }) }));

import { resetSharedProfileScope } from '../../../hooks/use-user-role';
import SchemaInspector from '../SchemaInspector';

const REFUSED = { errors: [{ message: 'Unauthorized: requires one of [Admin, Author]', errorType: 'Unauthorized' }] };

const settle = () =>
  act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

const renderAs = async (groups: string[], ruleJson?: Record<string, unknown>) => {
  state.fetchSharedAuthSession.mockResolvedValue(sessionInGroups(groups));
  render(
    <SchemaInspector
      selectedClass={{ id: 'c', name: 'Policy', attributes: {} } as never}
      selectedAttribute={{
        type: 'string',
        description: 'coverage / income <= 20',
        [X_AWS_IDP_VALIDATION_ENGINE]: 'z3',
        ...(ruleJson ? { [X_AWS_IDP_RULE_JSON]: ruleJson } : {}),
      }}
      selectedAttributeName="coverage_ratio"
      onUpdate={vi.fn()}
      isRuleSchema
    />,
  );
  await settle();
  await settle();
};

const button = (label: string) => screen.queryByRole('button', { name: label });

beforeEach(() => {
  resetSharedProfileScope();
  state.fetchSharedAuthSession.mockReset();
  state.generate.mockReset();
  state.graphql
    .mockReset()
    .mockImplementation(({ query }: { query: unknown }) =>
      String(query).includes('getMyProfile')
        ? Promise.resolve({ data: { getMyProfile: { allowedConfigVersions: [], allowedTestSets: [] } } })
        : state.generate(),
    );
});

describe('Generate RuleJSON and Regenerate are offered to the roles the API admits', () => {
  describe.each(ALL_APP_GROUPS)('a user in the %s group', (group) => {
    const allowed = () => groupsAdmittedByAll(CONFIGURATION_ACTIONS['generate-rule-json'].operations).includes(group);

    it('is offered Generate RuleJSON on a rule with none exactly when the server admits the group', async () => {
      await renderAs([group]);
      // The section renders for every group: a missing button is the gate.
      expect(screen.getByText('RuleJSON (Symbolic Z3)')).toBeInTheDocument();
      expect(button('Generate RuleJSON') !== null).toBe(allowed());
      expect(screen.queryByText('No RuleJSON is configured for this rule.') !== null).toBe(!allowed());
    });

    it('is offered Regenerate on a rule with RuleJSON exactly when the server admits the group', async () => {
      await renderAs([group], { rule_id: 'r', parameters: [], constraints: [] });
      expect(screen.getByText('RuleJSON configured')).toBeInTheDocument();
      expect(button('Regenerate') !== null).toBe(allowed());
    });
  });
});

describe('a refused generation is shown with the permission text', () => {
  it('names what was refused instead of "Unexpected error"', async () => {
    state.generate.mockRejectedValue(REFUSED);
    await renderAs(['Author']);
    button('Generate RuleJSON')!.click();
    await settle();

    expect(state.generate).toHaveBeenCalled();
    await waitFor(() =>
      expect(
        screen.getByText(
          'You do not have permission to generate RuleJSON. If your account is new, ask an administrator to assign it a role.',
        ),
      ).toBeInTheDocument(),
    );
  });
});
