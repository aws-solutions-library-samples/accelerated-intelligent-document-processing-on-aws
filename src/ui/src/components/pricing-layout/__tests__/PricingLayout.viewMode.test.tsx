// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Pricing's view switch is the shared drop-down: Form View by default, and Form, JSON
 * and YAML View offered (no Table View, which only Model Limits has).
 */

import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="raw-editor" /> }));
// Stable objects: the page re-syncs its views whenever the hook returns a new one.
const data = vi.hoisted(() => ({ pricing: { pricing: [] }, defaults: { pricing: [] }, nonChargeable: {} }));
vi.mock('../../../hooks/use-pricing', () => ({
  default: () => ({
    pricing: data.pricing,
    defaultPricing: data.defaults,
    nonChargeableUnits: data.nonChargeable,
    loading: false,
    refreshing: false,
    error: null,
    fetchPricing: vi.fn(),
    updatePricing: vi.fn(),
    restoreDefaultPricing: vi.fn(),
  }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import PricingLayout from '../PricingLayout';

describe('Pricing view switch', () => {
  it('defaults to Form View and offers Form, JSON and YAML View', () => {
    const { container } = render(
      <IntlProvider locale="en" defaultLocale="en">
        <PricingLayout />
      </IntlProvider>,
    );
    const viewSwitch = createWrapper(container)
      .findAllButtonDropdowns()
      .find((d) => d.findNativeButton().getElement().getAttribute('aria-label')?.startsWith('View: '))!;

    expect(viewSwitch.findNativeButton().getElement().textContent).toBe('Form View');
    act(() => viewSwitch.openDropdown());
    expect(viewSwitch.findItems().map((item) => item.getElement().textContent)).toEqual(['Form View', 'JSON View', 'YAML View']);

    act(() => viewSwitch.findItemById('json')!.click());
    expect(viewSwitch.findNativeButton().getElement().textContent).toBe('JSON View');
    expect(container.querySelector('[data-testid="raw-editor"]')).not.toBeNull();
  });
});
