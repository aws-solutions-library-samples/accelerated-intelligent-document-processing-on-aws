// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Pricing page groups the table by the service part of each entry's name
 * (`<service>/<api>`), and that name is the user's. A service named after an
 * `Object.prototype` key (`constructor`, `toString`, `__proto__`) must be grouped,
 * labelled and ordered like any other service. On a plain object, `grouped[name]`
 * reads the inherited member, so the page threw on `.push` and rendered nothing;
 * the display-name and display-order lookups read the same inherited members.
 *
 * The page is rendered for real; only `usePricing` and `useUserRole` are mocked.
 */

import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('@monaco-editor/react', () => ({ default: () => null }));

const pricingState = vi.hoisted(() => ({ pricing: null as unknown }));
vi.mock('../../../hooks/use-pricing', () => ({
  default: () => ({
    pricing: pricingState.pricing,
    defaultPricing: { pricing: [] },
    nonChargeableUnits: {},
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

const sectionHeaders = (container: HTMLElement): string[] =>
  createWrapper(container)
    .findAllExpandableSections()
    .map((section) => section.findHeaderText()?.getElement().textContent ?? '');

describe('Pricing page service names', () => {
  it.each([
    ['__proto__', '__proto__ Pricing'],
    ['constructor', 'Constructor Pricing'],
    ['toString', 'ToString Pricing'],
    ['hasOwnProperty', 'HasOwnProperty Pricing'],
  ])('groups, labels and orders a service named %s like any other', (service, header) => {
    // Listed before Bedrock, so the order shown is the display order, not the input order.
    pricingState.pricing = {
      pricing: [
        { name: `${service}/custom-api`, units: [{ name: 'requests', price: '0.5' }] },
        { name: 'bedrock/m', units: [{ name: 'inputTokens', price: '2.0E-6' }] },
      ],
    };
    const { container } = render(
      <IntlProvider locale="en" defaultLocale="en">
        <PricingLayout />
      </IntlProvider>,
    );
    expect(sectionHeaders(container)).toEqual(['Amazon Bedrock Pricing', header]);
  });
});
