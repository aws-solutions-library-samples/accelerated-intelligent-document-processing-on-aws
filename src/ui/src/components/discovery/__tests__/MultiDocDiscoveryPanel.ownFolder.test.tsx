// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A Discovery-bucket folder job reads only the signed-in user's own uploads, under
// `discovery-uploads/<sub>/`. The S3 path form therefore fills that folder in when
// the Discovery bucket is chosen and says where it is, and the start sends it.
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { ownDiscoveryUploadFolder, prefixForBucket } from '../ownUploadFolder';

const SUB = '11111111-2222-3333-4444-555555555555';
const OWN = `discovery-uploads/${SUB}/`;

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../api/discovery-zip-upload', () => ({ uploadDiscoveryZip: vi.fn() }));
vi.mock('../../../graphql/generated', () => ({
  startMultiDocDiscovery: 'startMultiDocDiscovery',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
}));
vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket', InputBucket: 'input-bucket' } }),
}));

const { versionsHook } = vi.hoisted(() => {
  const versions = [{ versionName: 'staging', isActive: false, adminOnlyWrite: false }];
  const options = [{ value: 'staging', label: 'staging' }];
  const getVersionOptions = () => options;
  const fetchVersions = () => undefined;
  return { versionsHook: () => ({ versions, loading: false, getVersionOptions, fetchVersions }) };
});
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: versionsHook }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: false, canWrite: true, loading: false, sessionError: false, subject: SUB }),
}));

import MultiDocDiscoveryPanel from '../MultiDocDiscoveryPanel';

const starts = () => graphql.mock.calls.filter(([a]) => a.query === 'startMultiDocDiscovery').map(([a]) => a.variables);

beforeEach(() => {
  graphql.mockReset();
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
    if (query === 'startMultiDocDiscovery') {
      return { data: { startMultiDocDiscovery: { jobId: 'job-1', status: 'QUEUED', jobType: 'multi-document' } } };
    }
    return { data: {} };
  });
});

describe('prefixForBucket', () => {
  it('fills the own folder for the Discovery bucket and clears it for another', () => {
    expect(ownDiscoveryUploadFolder(SUB)).toBe(OWN);
    expect(ownDiscoveryUploadFolder(null)).toBeNull();
    expect(prefixForBucket('discovery-bucket', 'discovery-bucket', '', OWN)).toBe(OWN);
    expect(prefixForBucket('input-bucket', 'discovery-bucket', OWN, OWN)).toBe('');
    expect(prefixForBucket('discovery-bucket', 'discovery-bucket', 'typed/', OWN)).toBe('typed/');
    expect(prefixForBucket('discovery-bucket', 'discovery-bucket', '', null)).toBe('');
  });
});

describe('MultiDocDiscoveryPanel S3 path with the Discovery bucket', () => {
  it('offers the user their own upload folder and starts on it', async () => {
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <MultiDocDiscoveryPanel />
        </MemoryRouter>
      </IntlProvider>,
    );
    const wrapper = createWrapper(view.container);

    const [profile, bucket] = wrapper.findAllSelects();
    profile.openDropdown();
    profile.selectOptionByValue('staging');
    bucket.openDropdown();
    bucket.selectOptionByValue('discovery-bucket');

    const prefix = wrapper.findInput()!;
    await waitFor(() => expect(prefix.getInputValue()).toBe(OWN));
    expect(screen.getByText(new RegExp(`use a folder under ${OWN}`))).toBeTruthy();

    const start = screen.getByRole('button', { name: /Start Discovery/ }) as HTMLButtonElement;
    await waitFor(() => expect(start.disabled).toBe(false));
    await act(async () => {
      fireEvent.click(start);
    });

    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(starts()[0]).toMatchObject({ s3Bucket: 'discovery-bucket', s3Prefix: OWN, configVersion: 'staging' });
  });
});
