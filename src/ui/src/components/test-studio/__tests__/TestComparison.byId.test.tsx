// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The comparison resolves its runs by id alone. The run list keeps a run selected after
 * another date range is loaded, so a comparison can name a run the list no longer shows;
 * it must still load it, without a date range or the list's `timePeriod`.
 */

import { render, waitFor } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../graphql/generated', () => ({ compareTestRuns: 'compareTestRuns' }));

import TestComparison from '../TestComparison';

describe('the comparison', () => {
  it('asks for exactly the selected runs, by id, and for nothing else', async () => {
    graphql.mockResolvedValue({ data: { compareTestRuns: { configs: [], metrics: JSON.stringify({}) } } });
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <TestComparison preSelectedTestRunIds={['in-range-20261203-101010', 'older-20250101-090000']} />
        </MemoryRouter>
      </IntlProvider>,
    );
    await waitFor(() => expect(graphql).toHaveBeenCalled());
    expect(graphql.mock.calls).toEqual([
      [{ query: 'compareTestRuns', variables: { testRunIds: ['in-range-20261203-101010', 'older-20250101-090000'] } }],
    ]);
  });
});
