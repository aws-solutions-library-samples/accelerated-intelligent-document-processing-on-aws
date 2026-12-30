// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The type badges of the schema builder: English without a provider, catalog text under `fr-CA`
 * (class names and JSON Schema types inside a badge stay as stored).
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider, createIntl } from 'react-intl';
import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { describe, expect, it } from 'vitest';
import { markedCatalog } from '../../../test-utils/markedCatalog';
import { DocumentTypeBadge, getTypeBadgeText } from '../utils/badgeHelpers';

const fr = createIntl({ locale: 'fr-CA', messages: markedCatalog() as Record<string, MessageFormatElement[]> });
const text = (attribute: Parameters<typeof getTypeBadgeText>[0], intl?: typeof fr) => getTypeBadgeText(attribute, intl)?.text;

describe('getTypeBadgeText', () => {
  it('writes the badge in English without an intl argument', () => {
    expect(text({})).toBe('any');
    expect(text({ type: 'string' })).toBe('string');
    expect(text({ type: 'array' })).toBe('array');
    expect(text({ type: 'array', items: { type: 'number' } })).toBe('array[number]');
    expect(text({ type: 'array', items: { properties: {} } })).toBe('array[object]');
    expect(text({ type: 'array', items: { $ref: '#/$defs/Address' } })).toBe('array[Address]');
    expect(text({ $ref: '#/$defs/Address' })).toBe('Address');
    expect(getTypeBadgeText(null)).toBeNull();
  });

  it('reads the badge from the catalog under fr-CA, with the data as stored', () => {
    expect(text({}, fr)).toBe('⟦any⟧');
    expect(text({ type: 'string' }, fr)).toBe('string');
    expect(text({ type: 'array' }, fr)).toBe('⟦array⟧');
    expect(text({ type: 'array', items: { type: 'number' } }, fr)).toBe('⟦array[⟧number⟦]⟧');
    expect(text({ type: 'array', items: { properties: {} } }, fr)).toBe('⟦array[object]⟧');
    expect(text({ type: 'array', items: { $ref: '#/$defs/Address' } }, fr)).toBe('⟦array[⟧Address⟦]⟧');
  });
});

describe('DocumentTypeBadge', () => {
  it.each([
    [false, 'Document Type'],
    [true, 'Policy Type'],
  ])('reads rule schema %s as %s', (isRuleSchema, expected) => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <DocumentTypeBadge isRuleSchema={isRuleSchema} />
      </IntlProvider>,
    );
    expect(screen.getByText(expected)).toBeInTheDocument();
  });
});
