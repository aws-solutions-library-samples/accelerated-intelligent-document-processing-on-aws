// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The review work table's Reason column keeps a least width (#3062).
 *
 * Reason is the one column without a width, so it took what the fixed-width columns
 * left, and on a narrow page that was a word per line. With a least width the reason
 * stays readable and the table scrolls sideways instead.
 */

import React from 'react';
import { render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it } from 'vitest';

import WorkItemsTable, { REASON_COLUMN_MIN_WIDTH } from '../WorkItemsTable';
import type { WorkItem } from '../work-items';

const ITEM: WorkItem = {
  id: 'inbound/a.pdf',
  source: 'production',
  objectKey: 'inbound/a.pdf',
  name: 'a.pdf',
  queue: 'default',
  escalated: false,
  priority: null,
  enqueuedAt: null,
  reason: null,
  extraReasons: 0,
  routingReason: 'The total is above the limit the claims team signs off without a second look.',
  policyFailureCount: 0,
  state: 'OPEN',
  assignedTo: null,
  assignedToYou: false,
  assignedToMe: false,
  href: '#/edit',
};

describe('WorkItemsTable Reason column', () => {
  it('has a least width, so a reason does not wrap a word per line', () => {
    const { container } = render(
      <IntlProvider locale="en" defaultLocale="en">
        <WorkItemsTable items={[ITEM]} title="Items" columns={['document', 'queue', 'reason', 'state']} preferencesKey="reason-width" />
      </IntlProvider>,
    );
    const headers = createWrapper(container).findTable()!.findColumnHeaders();
    const reason = headers.find((header) => header.getElement().textContent?.includes('Reason'));
    expect(reason).toBeTruthy();
    expect(REASON_COLUMN_MIN_WIDTH).toBeGreaterThanOrEqual(200);
    expect(reason!.getElement().style.minWidth).toBe(`${REASON_COLUMN_MIN_WIDTH}px`);
  });
});
