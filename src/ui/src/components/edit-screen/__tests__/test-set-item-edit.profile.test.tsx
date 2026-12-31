// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Which Configuration Profile a Test Studio document's edit page reads its classes and
 * schema from, when the labels carry no profile stamp, over the real adapter and slots.
 *
 * The stack-managed test sets declare no profile, and are paired with the managed
 * profile of the same name (`realkie-fcc-verified`, `fake-w2`, ...). The editor used to
 * fall through to the active profile, `default` on a new stack, which holds the preset the
 * stack was deployed with: on a lending stack it has no Invoice class, so on
 * RealKIE-FCC-Verified Add item and Add field were never offered. A set that
 * does declare one (ExtractBench Pro's) was no better off: the page never passed the
 * declaration to the editor. Only `useConfiguration` and the profile list are mocked, so
 * the assertion is on the profile the page actually asks for.
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
const requested: (string | null)[] = [];
const queue: { configVersion: string | null } = { configVersion: null };
/** The caller's configuration scope (null: unrestricted) and the profiles listed for it. */
const caller: { scope: string[] | null; listed: string[] } = { scope: null, listed: [] };
const ALL_PROFILES = ['default', 'realkie-fcc-verified', 'extractbenchpro'];

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../contexts/app', () => ({
  default: () => ({ setErrorMessage: vi.fn(), setSuccessMessage: vi.fn(), user: { username: 'au' } }),
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: { TestSetBucket: 'test-set-bucket' } }) }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({
    isAdmin: false,
    isAuthor: true,
    isReviewer: false,
    isAnnotator: false,
    canAnnotate: true,
    canWorkTestSetQueues: false,
    loading: false,
    allowedConfigVersions: caller.scope,
  }),
}));
vi.mock('../../../hooks/use-test-doc-pages', () => ({
  default: () => ({ pages: [], isLoading: false, error: null, previewUnavailable: false }),
}));
vi.mock('../../../hooks/use-configuration', () => ({
  default: (versionName: string | null) => {
    requested.push(versionName);
    return { mergedConfig: null };
  },
}));
// A new stack: `default` is active, and the managed profiles are listed beside it, as far
// as the caller's scope lets the list show them.
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: caller.listed.map((versionName) => ({ versionName, isActive: versionName === 'default' })),
    loaded: true,
  }),
}));
vi.mock('../../review-queues/ReviewQueuesLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('../SectionEditor', () => ({
  default: ({ headerExtras }: { headerExtras?: (ctx: unknown) => React.ReactNode }) => <div data-testid="editor">{headerExtras?.({})}</div>,
}));

import { getAnnotationQueueDocument } from '../../../graphql/generated';
import TestSetItemEdit from '../TestSetItemEdit';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

beforeEach(() => {
  document.body.innerHTML = '';
  requested.length = 0;
  queue.configVersion = null;
  caller.scope = null;
  caller.listed = [...ALL_PROFILES];
  // The baseline carries no `metadata.config_version` stamp.
  global.fetch = vi.fn(() => Promise.resolve({ ok: true, text: () => Promise.resolve('{}') })) as never;
  graphql.mockReset().mockImplementation(async ({ query, variables }: { query: unknown; variables?: { testSetId?: string } }) => {
    if (query === getAnnotationQueueDocument) {
      const testSetId = variables?.testSetId ?? '';
      return {
        data: {
          getAnnotationQueue: {
            testSetId,
            name: testSetId,
            configVersion: queue.configVersion,
            releaseReasons: [],
            draftVersion: null,
            baseVersion: null,
            documents: [
              {
                objectKey: 'a.pdf',
                inputKey: `${testSetId}/input/a.pdf`,
                claimedByMe: false,
                assignedTo: null,
                reviewed: false,
                skipped: false,
                labelSource: 'uploaded',
                reviewObjectKey: null,
                sections: [{ sectionId: '1', baselineKey: `${testSetId}/baseline/a.pdf/sections/1/result.json`, pageIndices: [0] }],
              },
            ],
          },
        },
      };
    }
    if (String(query).includes('getFilePresignedUrl')) return { data: { getFilePresignedUrl: { presignedUrl: 'https://signed' } } };
    return { data: {} };
  });
});

const renderItem = (testSetId: string) =>
  render(
    <MemoryRouter>
      <TestSetItemEdit testSetId={testSetId} objectKey="a.pdf" />
    </MemoryRouter>,
    { wrapper: English },
  );

const settledOn = async (profile: string) => {
  // Once the queue has loaded, every profile the page asks for is this one: nothing
  // later moves it back to the active profile.
  await waitFor(() =>
    expect(graphql.mock.calls.some(([arg]) => (arg as { query: unknown }).query === getAnnotationQueueDocument)).toBe(true),
  );
  await waitFor(() => expect(requested.at(-1)).toBe(profile));
  const from = requested.indexOf(profile);
  expect(new Set(requested.slice(from))).toEqual(new Set([profile]));
};

describe("the profile a Test Studio item's editor reads", () => {
  it('is the managed profile named after a stack-managed test set that declares none', async () => {
    renderItem('realkie-fcc-verified');
    await settledOn('realkie-fcc-verified');
  });

  it('is the profile the test set declares, which the queue now carries', async () => {
    // ExtractBench Pro's stratified set matches no profile by name: only its declaration
    // names the profile.
    queue.configVersion = 'extractbenchpro';
    renderItem('extractbenchpro-stratified');
    await settledOn('extractbenchpro');
  });

  it('is the active profile when the set declares none and no profile has its name', async () => {
    renderItem('my-uploads');
    await settledOn('default');
  });
});

describe("the notice on a Test Studio item's editor when the set's profile cannot be read", () => {
  const notice = () => document.body.textContent ?? '';

  it('names the declared profile when it is outside the caller scope, and asks for none', async () => {
    caller.scope = ['tenant-a_*'];
    caller.listed = ['tenant-a_dev'];
    queue.configVersion = 'extractbenchpro';
    renderItem('extractbenchpro-stratified');
    await waitFor(() =>
      expect(notice()).toContain(
        'This test set uses the extractbenchpro configuration profile, which is not one you may read, so Edit Page Grouping lists no classes',
      ),
    );
    expect(requested.filter(Boolean)).toEqual([]);
  });

  it('is not shown when the declared profile is readable', async () => {
    queue.configVersion = 'extractbenchpro';
    renderItem('extractbenchpro-stratified');
    await settledOn('extractbenchpro');
    expect(notice()).not.toContain('which is not one you may read');
  });

  it('is not shown when the set has no profile of its own and the built-in default is used', async () => {
    caller.scope = ['tenant-a_*'];
    caller.listed = ['tenant-a_dev'];
    renderItem('my-uploads');
    await waitFor(() => expect(graphql).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(notice()).not.toContain('which is not one you may read');
  });
});
