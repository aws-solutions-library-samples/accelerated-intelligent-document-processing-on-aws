// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The draft-labeling dialog offers another revision only of a profile the user may
 * write. The server refuses anyone but an Admin another revision of `default` or a
 * stack-managed profile (ConfigurationManager.revision_run_refusal), so offering one
 * would end in a 403 after the user had chosen it.
 */

import { render, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({ getConfigVersions: 'getConfigVersions', getTestSetDocuments: 'getTestSetDocuments' }));
vi.mock('../TestSetDetail', () => ({
  renderConfidence: () => null,
  renderLabelSource: (s: string | null) => s ?? '',
}));
const role = { isAdmin: false };
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
const selectorProps: Array<{ profileName?: string | null; currentOnly?: boolean }> = [];
vi.mock('../../common/ConfigRevisionSelector', () => ({
  default: (props: { profileName?: string | null; currentOnly?: boolean }) => {
    selectorProps.push(props);
    return null;
  },
}));

// Imported after the mocks, which vitest hoists.
import GenerateDraftLabelsModal from '../GenerateDraftLabelsModal';

const PROFILES = [
  { versionName: 'default', isActive: true, adminOnlyWrite: true },
  { versionName: 'acme-invoices', isActive: false, adminOnlyWrite: false },
];

const chooseProfile = async (name: string) => {
  const select = createWrapper(document.body).findSelect()!;
  await waitFor(() => {
    select.openDropdown();
    expect(select.findDropdown().findOptionByValue(name)).not.toBeNull();
  });
  select.selectOptionByValue(name);
};

const lastPropsFor = (name: string) => [...selectorProps].reverse().find((p) => p.profileName === name);

describe('GenerateDraftLabelsModal revision picker', () => {
  beforeEach(() => {
    selectorProps.length = 0;
    graphql.mockReset();
    graphql.mockImplementation((args: { query: string }) =>
      Promise.resolve(
        args.query === 'getConfigVersions'
          ? { data: { getConfigVersions: { versions: PROFILES } } }
          : { data: { getTestSetDocuments: { documents: [], nextToken: null, totalCount: 0 } } },
      ),
    );
  });

  it.each([
    [false, 'default', true],
    [false, 'acme-invoices', false],
    [true, 'default', false],
  ])('isAdmin=%s, profile %s: current revision only = %s', async (isAdmin, profile, currentOnly) => {
    role.isAdmin = isAdmin;
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <GenerateDraftLabelsModal visible testSetId="ts1" setTotalCount={0} onDismiss={vi.fn()} onSubmit={vi.fn()} />
      </IntlProvider>,
    );
    await chooseProfile(profile);
    await waitFor(() => expect(lastPropsFor(profile)?.currentOnly).toBe(currentOnly));
  });
});
