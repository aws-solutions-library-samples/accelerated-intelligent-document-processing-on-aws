// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A completed Policy Discovery job shows its structured warnings in a warning Alert,
// below the unchanged status message.
import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../graphql/generated', () => ({
  listDiscoveryJobs: 'listDiscoveryJobs',
  onDiscoveryJobStatusChange: 'onDiscoveryJobStatusChange',
  getConfigVersion: 'getConfigVersion',
  updateConfiguration: 'updateConfiguration',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true }) }));

import DiscoveryJobDetails from '../DiscoveryJobDetails';

const STATUS = "Extracted 2 rules — appended to policy_classes in version 'rules'. View in Configuration → Policy Schema.";

const job = (warnings?: unknown) => ({
  jobId: 'j1',
  status: 'COMPLETED',
  version: 'rules',
  discoveredClassName: 'statement_ab12cd34',
  statusMessage: STATUS,
  ...(warnings === undefined ? {} : { warnings: JSON.stringify(warnings) }),
});

const renderJob = async (warnings?: unknown) => {
  graphql.mockResolvedValue({ data: { listDiscoveryJobs: { DiscoveryJobs: [job(warnings)] } } });
  const view = render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={['/job/j1']}>
        <Routes>
          <Route path="/job/:jobId" element={<DiscoveryJobDetails />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );
  await screen.findByText(STATUS);
  return createWrapper(view.container);
};

beforeEach(() => graphql.mockReset());

describe('DiscoveryJobDetails warnings', () => {
  it('shows a sample upload and flagged rules in one warning Alert', async () => {
    const wrapper = await renderJob([
      { code: 'SAMPLE_INPUT', message: 'The uploaded document looks like a sample, not a policy.' },
      { code: 'DOCUMENT_SPECIFIC_RULE', rule: 'r', text: '10/31/2024', message: "Rule 'r' may hold values from one document: 10/31/2024" },
    ]);
    const alerts = wrapper.findAllAlerts().filter((a) => a.getElement().textContent?.includes('looks like a sample'));
    expect(alerts).toHaveLength(1);
    const alert = alerts[0];
    expect(alert.findHeader()?.getElement().textContent).toBe('This document looks like a sample');
    expect(alert.findContent().getElement().textContent).toContain("Rule 'r' may hold values from one document: 10/31/2024");
  });

  it('names flagged rules when the upload was a policy', async () => {
    const wrapper = await renderJob([
      { code: 'DOCUMENT_SPECIFIC_RULE', rule: 'r', message: "Rule 'r' may hold values from one document: $5.47" },
    ]);
    const headers = wrapper.findAllAlerts().map((a) => a.findHeader()?.getElement().textContent);
    expect(headers).toContain('Some rules may hold values from one document');
  });

  it('shows no warning Alert for a job without warnings', async () => {
    const wrapper = await renderJob();
    const headers = wrapper.findAllAlerts().map((a) => a.findHeader()?.getElement().textContent);
    expect(headers).not.toContain('Some rules may hold values from one document');
    expect(headers).not.toContain('This document looks like a sample');
  });
});
