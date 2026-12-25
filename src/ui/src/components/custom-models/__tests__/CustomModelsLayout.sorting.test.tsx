// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The fine-tuning jobs table sorts. Its headers were drawn as sortable, but the table wired no
 * sorting, so a click changed nothing. A text column collates in the UI's language (in French
 * (Canada) "côte" before "coté"), and the Training Data column sorts by what it shows, which is
 * the test set's id when the job records no test set name.
 */

import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));

import CustomModelsLayout from '../CustomModelsLayout';

const job = (jobId: string, jobName: string, testSetName: string | null, testSetId: string) => ({
  jobId,
  jobName,
  status: 'COMPLETED',
  baseModelId: 'amazon.nova-lite-v1:0',
  testSetId,
  testSetName,
  createdAt: '2026-12-01T00:00:00.000Z',
});

beforeEach(() => {
  mockGraphql.mockReset();
  mockGraphql.mockResolvedValue({
    data: {
      listFinetuningJobs: {
        items: [job('j1', 'coté', null, 'b-set'), job('j2', 'côte', 'a-set', 'z-set')],
        nextToken: null,
        complete: true,
      },
    },
  });
});

// Columns: selection, Job Name, Status, Base Model, On-Demand Deployment, Training Data, ...
const JOB_NAME = 2;
const TRAINING_DATA = 6;

const renderJobs = async () => {
  const { container } = render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={{}}>
      <CustomModelsLayout />
    </IntlProvider>,
  );
  await screen.findByText('côte');
  return createWrapper(container).findTable()!;
};

const jobNames = (table: Awaited<ReturnType<typeof renderJobs>>) => table.findRows().map((row) => row.find('a')!.getElement().textContent);

describe('CustomModelsLayout jobs table sorting', () => {
  it('sorts the Job Name column in the UI language', async () => {
    const table = await renderJobs();
    expect(jobNames(table)).toEqual(['coté', 'côte']);
    act(() => table.findColumnSortingArea(JOB_NAME)!.click());
    expect(jobNames(table)).toEqual(['côte', 'coté']);
  });

  it('sorts the Training Data column by what it shows', async () => {
    const table = await renderJobs();
    act(() => table.findColumnSortingArea(TRAINING_DATA)!.click());
    // a-set (a name), then b-set (the id shown for a job with no name).
    expect(jobNames(table)).toEqual(['côte', 'coté']);
  });
});
