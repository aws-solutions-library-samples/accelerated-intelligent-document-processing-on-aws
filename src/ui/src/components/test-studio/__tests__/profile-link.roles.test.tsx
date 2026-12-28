// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Test Studio's run profile links to its Configuration page only for a caller who opens
 * that page. What has to hold: on the run list and the run comparison, an Author is given
 * the profile as a link, and a user in Annotator and Reviewer (who opens Test Studio as an
 * Annotator but not the Configuration page) as text, so no link leads to the access notice.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const roleRef = vi.hoisted(() => ({ current: { groups: [] as string[] } }));
const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../hooks/use-user-role', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../hooks/use-user-role')>()),
  default: () => roleRef.current,
}));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [{ versionName: 'lending' }] }) }));

import TestComparison from '../TestComparison';
import TestResultsList from '../TestResultsList';

const CASES: Array<[string, string[], boolean]> = [
  ['an Author', ['Author'], true],
  ['an Annotator + Reviewer user', ['Annotator', 'Reviewer'], false],
];

const expectProfile = async (linked: boolean) => {
  const name = (await screen.findAllByText('lending', undefined, { timeout: 3000 }))[0];
  if (linked) expect(name.closest('a')?.getAttribute('href')).toBe('#/documents/config/lending');
  else expect(name.closest('a')).toBeNull();
};

beforeEach(() => {
  document.body.innerHTML = '';
  graphql.mockReset();
});

describe('the run comparison', () => {
  it.each(CASES)('gives %s (%j) the profile, linked: %s', async (_who, groups, linked) => {
    roleRef.current = { groups };
    const run = { status: 'COMPLETE', testSetName: 'set', context: 'ctx', configVersion: 'lending' };
    graphql.mockResolvedValue({
      data: { compareTestRuns: { configs: [], metrics: JSON.stringify({ 'run-a': run, 'run-b': run }) } },
    });
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
        </MemoryRouter>
      </IntlProvider>,
    );
    await expectProfile(linked);
  });
});

describe('the run list', () => {
  it.each(CASES)('gives %s (%j) the profile, linked: %s', async (_who, groups, linked) => {
    roleRef.current = { groups };
    graphql.mockResolvedValue({
      data: {
        getTestRuns: [
          { testRunId: 'run-a', testSetName: 'set', status: 'COMPLETE', configVersion: 'lending', createdAt: '2026-12-01T00:00:00Z' },
        ],
      },
    });
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <TestResultsList
            timePeriodHours={24}
            setTimePeriodHours={() => undefined}
            selectedItems={[]}
            setSelectedItems={() => undefined}
            onTestComplete={() => undefined}
          />
        </MemoryRouter>
      </IntlProvider>,
    );
    await expectProfile(linked);
  });
});
