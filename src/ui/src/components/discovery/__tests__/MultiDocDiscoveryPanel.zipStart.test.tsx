// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A zip start names the upload it starts on. uploadMultiDocDiscoveryZip mints a new
// key for every upload, and startMultiDocDiscovery refuses a zip start whose
// s3Prefix is not that key, so the panel must pass back the objectKey the upload
// returned.
import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

const OBJECT_KEY = 'multi-doc-discovery/uploads/sub-1/0b7c2f3e-1d2a-4b5c-8d9e-0f1a2b3c4d5e/docs.zip';

const { graphql, uploadDiscoveryZip } = vi.hoisted(() => ({ graphql: vi.fn(), uploadDiscoveryZip: vi.fn() }));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../api/discovery-zip-upload', () => ({ uploadDiscoveryZip }));
vi.mock('../../../graphql/generated', () => ({
  startMultiDocDiscovery: 'startMultiDocDiscovery',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket' } }) }));

const { versionsHook } = vi.hoisted(() => {
  const versions = [
    { versionName: 'production', isActive: true, adminOnlyWrite: false },
    { versionName: 'staging', isActive: false, adminOnlyWrite: false },
  ];
  const options = [
    { value: 'production', label: 'production' },
    { value: 'staging', label: 'staging' },
  ];
  const getVersionOptions = () => options;
  const fetchVersions = () => undefined;
  return { versionsHook: () => ({ versions, loading: false, getVersionOptions, fetchVersions }) };
});
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: versionsHook }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: false, canWrite: true, loading: false, sessionError: false }),
}));

import MultiDocDiscoveryPanel from '../MultiDocDiscoveryPanel';

const starts = () => graphql.mock.calls.filter(([a]) => a.query === 'startMultiDocDiscovery').map(([a]) => a.variables);

beforeEach(() => {
  graphql.mockReset();
  uploadDiscoveryZip.mockReset();
  uploadDiscoveryZip.mockResolvedValue(OBJECT_KEY);
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDiscoveryJobs') return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
    if (query === 'startMultiDocDiscovery') {
      return { data: { startMultiDocDiscovery: { jobId: 'job-1', status: 'QUEUED', jobType: 'multi-document' } } };
    }
    return { data: {} };
  });
});

describe('MultiDocDiscoveryPanel zip start', () => {
  it('starts on the objectKey the upload returned', async () => {
    const view = render(
      <IntlProvider locale="en" defaultLocale="en">
        <MemoryRouter>
          <MultiDocDiscoveryPanel />
        </MemoryRouter>
      </IntlProvider>,
    );
    const wrapper = createWrapper(view.container);

    const profile = wrapper.findSelect()!;
    profile.openDropdown();
    profile.selectOptionByValue('staging');

    fireEvent.click(screen.getByText('Zip Upload'));
    const fileInput = await waitFor(() => {
      const input = view.container.querySelector('input[type="file"]') as HTMLInputElement | null;
      expect(input).not.toBeNull();
      return input!;
    });
    const zip = new File(['PK'], 'docs.zip', { type: 'application/zip' });
    fireEvent.change(fileInput, { target: { files: [zip] } });

    const start = screen.getByRole('button', { name: /Start Discovery/ }) as HTMLButtonElement;
    await waitFor(() => expect(start.disabled).toBe(false));
    await act(async () => {
      fireEvent.click(start);
    });

    await waitFor(() => expect(starts()).toHaveLength(1));
    expect(uploadDiscoveryZip).toHaveBeenCalledWith(zip, 'staging');
    expect(starts()[0]).toMatchObject({ configVersion: 'staging', zipFileName: 'docs.zip', s3Prefix: OBJECT_KEY });
  });
});
