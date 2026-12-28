// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The screen-reader text handed to dnd-kit on the Routing Rules tab is built once per set of rule
 * ids and order, not on every render: the same rules shown again give `DndContext` the same
 * `accessibility` object, and a new order gives a new one.
 */

import React from 'react';
import { render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../review-queues/reviewer-assignment', () => ({ listReviewQueues: () => Promise.resolve([]) }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../common/download-func', () => ({ exportToTextFile: vi.fn() }));

const seen = vi.hoisted(() => [] as unknown[]);
vi.mock('@dnd-kit/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@dnd-kit/core')>();
  return {
    ...actual,
    DndContext: (props: React.ComponentProps<typeof actual.DndContext>) => {
      seen.push(props.accessibility);
      return <actual.DndContext {...props} />;
    },
  };
});

import RoutingLayout from '../RoutingLayout';
import type { RoutingRule } from '../routing-types';

const rule = (id: string): RoutingRule => ({
  id,
  label: `Label of ${id}`,
  enabled: true,
  conditions: [{ input: 'missing_required_field_count', path: '', aggregate: 'any', test: '> 0' }],
  actions: [{ type: 'review_queue', queue: 'default' }],
  reason: '',
});

const layout = (ids: string[]) => {
  const routing = {
    tables: [
      {
        id: 'review-routing',
        stage: 'after_policy_rule_validation',
        hit_policy: 'FIRST',
        engine: 'builtin',
        rules: ids.map(rule),
        default_outcome: { actions: [], reason: '' },
      },
    ],
    max_consecutive_placements: 3,
  };
  return (
    <IntlProvider locale="en" defaultLocale="en">
      <RoutingLayout
        routing={routing}
        onChange={vi.fn()}
        readOnly={false}
        reviewRoutingEnabled
        policyRuleValidationEnabled
        onOpenProcessingSettings={vi.fn()}
        defaults={routing}
        profileName="claims"
      />
    </IntlProvider>
  );
};

beforeEach(() => {
  seen.splice(0);
});

describe('the drag text of the routing rules table', () => {
  it('keeps the same object while the same rules are shown again, and a new one for a new order', () => {
    const { rerender } = render(layout(['a', 'b', 'c']));
    const first = seen.at(-1);
    expect(first).toBeTruthy();
    rerender(layout(['a', 'b', 'c']));
    expect(seen.at(-1)).toBe(first);
    rerender(layout(['b', 'a', 'c']));
    expect(seen.at(-1)).not.toBe(first);
  });
});
