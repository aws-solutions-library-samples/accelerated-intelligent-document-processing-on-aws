// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { pricingUnitLabel, pricingUnitMessages } from '../pricing-unit-labels';

const fr = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: { 'common.pricingUnit.inputTokens': 'jetons d’entrée', 'common.pricingUnit.gbSeconds': 'Go-secondes' },
  onError: () => undefined,
});
const en = createIntl({ locale: 'en', defaultLocale: 'en' });

describe('pricingUnitLabel', () => {
  it('gives the translated label under fr-CA', () => {
    expect(pricingUnitLabel('inputTokens', fr)).toBe('jetons d’entrée');
    expect(pricingUnitLabel('gb_seconds', fr)).toBe('Go-secondes');
  });

  it('shows every unit as stored under en', () => {
    for (const unit of Object.keys(pricingUnitMessages)) expect(pricingUnitLabel(unit, en)).toBe(unit);
  });

  it('shows an unknown unit as stored', () => {
    expect(pricingUnitLabel('widgets', fr)).toBe('widgets');
    expect(pricingUnitLabel('constructor', fr)).toBe('constructor');
  });

  it('holds the nine units the stack prices or meters', () => {
    expect(Object.keys(pricingUnitMessages).sort()).toEqual(
      [
        'cacheReadInputTokens',
        'cacheWriteInputTokens',
        'documents',
        'gb_seconds',
        'inputTokens',
        'outputTokens',
        'pages',
        'requests',
        'totalTokens',
      ].sort(),
    );
  });
});
