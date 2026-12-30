// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The deep link into the generate form (`?generate=1`, from the Document Schema tab's
 * Generate test set button) opens the form for a user who can write, and only once
 * the user's groups have loaded: the role arrives asynchronously, so a link read on
 * the first render would be dropped for every user.
 */

import { render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  deleteTestSets: 'deleteTestSets',
  getTestSets: 'getTestSets',
  estimateReviewEffort: 'estimateReviewEffort',
  getDraftLabelJob: 'getDraftLabelJob',
  updateTestSet: 'updateTestSet',
}));
const role = { isAdmin: false, canWrite: false, loading: true };
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
const noJob = async () => null;
const noJobs = async () => [];
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({
  default: () => ({ available: true, getJobStatus: noJob, listActiveJobs: noJobs }),
}));
vi.mock('../GenerateSyntheticDataModal', () => ({
  default: ({ visible }: { visible: boolean }) => (visible ? <div>generate form open</div> : null),
}));
vi.mock('../CreateTestSetWizard', () => ({ default: () => null }));
vi.mock('../AddDocumentsModals', () => ({ default: () => null }));
vi.mock('../TestSetDetail', () => ({
  labelAccuracyLegendTrigger: { id: 'testStudio.testSetDetail.legendTrigger', defaultMessage: 'Est. label accuracy' },
  LabelAccuracyLegend: () => null,
  renderLabelAccuracy: () => 'no tier',
}));
vi.mock('../ReviewEffortModal', () => ({ default: () => null }));

import TestSets from '../TestSets';

const page = (): React.JSX.Element => (
  <IntlProvider locale="en" defaultLocale="en">
    <MemoryRouter initialEntries={['/test-studio?tab=sets&generate=1&version=claims']}>
      <TestSets />
    </MemoryRouter>
  </IntlProvider>
);

describe('the deep link into the generate form', () => {
  beforeEach(() => {
    Object.assign(role, { isAdmin: false, canWrite: false, loading: true });
    graphql.mockReset();
    graphql.mockResolvedValue({ data: { getTestSets: [] } });
  });

  it.each([
    ['an Author', true],
    ['a user who cannot write', false],
  ])('waits for the role, then opens the form for %s only when they can write', async (_who, canWrite) => {
    const { rerender } = render(page());
    await waitFor(() => expect(graphql).toHaveBeenCalled());
    expect(screen.queryByText('generate form open')).toBeNull();

    Object.assign(role, { canWrite, loading: false });
    rerender(page());

    if (canWrite) {
      expect(await screen.findByText('generate form open')).toBeTruthy();
    } else {
      await waitFor(() => expect(graphql).toHaveBeenCalled());
      expect(screen.queryByText('generate form open')).toBeNull();
    }
  });
});
