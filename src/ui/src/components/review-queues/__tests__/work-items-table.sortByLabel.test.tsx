// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The HITL work table's Source column sorts by the source shown, in the UI's language. In
 * Korean, with the real catalog, a Test Studio row (테스트 스튜디오) sorts before a Production
 * one (프로덕션), where the stored values (`production`, `test-set`) put Production first.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it } from 'vitest';

import ko from '../../../i18n/ko.json';
import WorkItemsTable from '../WorkItemsTable';
import type { WorkItem } from '../work-items';

const KO = Object.fromEntries(Object.entries(ko as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

beforeEach(() => {
  localStorage.clear();
});

const row = (objectKey: string, source: WorkItem['source']): WorkItem => ({
  id: objectKey,
  source,
  objectKey,
  name: objectKey,
  queue: 'default',
  escalated: false,
  priority: null,
  enqueuedAt: null,
  reason: null,
  extraReasons: 0,
  routingReason: null,
  policyFailureCount: 0,
  state: 'OPEN',
  assignedTo: null,
  assignedToYou: false,
  assignedToMe: false,
  href: '#/edit',
});

describe('WorkItemsTable in Korean', () => {
  it('sorts the Source column by the source shown', () => {
    const { container } = render(
      <IntlProvider locale="ko" defaultLocale="en" messages={KO}>
        <WorkItemsTable
          items={[row('a-production.pdf', 'production'), row('b-test-set.pdf', 'test-set')]}
          title="Items"
          columns={['document', 'source']}
          preferencesKey="test-work-items-sort"
        />
      </IntlProvider>,
    );
    const table = createWrapper(container).findTable()!;
    act(() => table.findColumnSortingArea(2)!.click());
    const documents = table.findRows().map((_, i) =>
      table
        .findBodyCell(i + 1, 1)!
        .find('span[title]')!
        .getElement()
        .getAttribute('title'),
    );
    expect(documents).toEqual(['b-test-set.pdf', 'a-production.pdf']);
  });
});
