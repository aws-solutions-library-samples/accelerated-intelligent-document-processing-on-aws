// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Estimated Cost table groups rows by the context part of each metering key
 * (`<context>/<service>/<api>`), and the context comes from stored document data.
 * A context named after an `Object.prototype` key must get its rows and its
 * subtotal like any other. On a plain object, `contextGroups[name]` reads the
 * inherited member, so the table threw on `.push` and rendered nothing.
 */

import { render, screen, within } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

// One object for every render: the table re-derives its lookup when `pricing` changes identity.
const PRICING = vi.hoisted(() => ({
  pricing: {
    pricing: [
      { name: 'bedrock/m', units: [{ name: 'inputTokens', price: '0.01' }] },
      { name: 'textract/t', units: [{ name: 'pages', price: '0.5' }] },
    ],
  },
  nonChargeableUnits: {},
  loading: false,
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => PRICING }));

import MeteringTable from '../MeteringTable';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const rowTexts = (): string[] =>
  within(screen.getByRole('table'))
    .getAllByRole('row')
    .slice(1)
    .map((r) => r.textContent ?? '');

describe('Estimated Cost table context names', () => {
  it.each(['__proto__', 'constructor', 'toString', 'hasOwnProperty'])('gives a context named %s its rows and its subtotal', (context) => {
    render(
      <MeteringTable
        meteringData={{
          [`${context}/bedrock/m`]: { inputTokens: 100 },
          'OCR/textract/t': { pages: 2 },
        }}
      />,
      { wrapper: English },
    );
    const rows = rowTexts();
    // OCR is in the pipeline order and comes first; the other context follows it.
    expect(rows).toHaveLength(5);
    expect(rows[0]).toContain('OCR');
    expect(rows[1]).toContain('US$1.0000');
    expect(rows[2]).toContain(context);
    expect(rows[2]).toContain('US$1.0000');
    expect(rows[3]).toContain(context);
    expect(rows[3]).toContain('US$1.0000');
    expect(rows[3]).not.toContain('NaN');
    expect(rows[4]).toContain('US$2.0000');
  });
});
