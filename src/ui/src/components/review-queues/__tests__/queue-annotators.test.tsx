// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A queue is worked by the Annotators listed on it; an empty list means none (Admins
 * still work every queue). Review Management's Annotators column shows how many are
 * listed. Assign offers only those the selected items can go to, which the server decides
 * (assign-eligible-annotators.test.tsx).
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: vi.fn() }),
}));

import { AnnotatorsCell } from '../QueuesPage';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

describe('the Annotators column', () => {
  it('shows the number of listed Annotators, with their names on hover', () => {
    render(<AnnotatorsCell eligible={['a@example.com', 'b@example.com']} />, { wrapper: English });
    const cell = screen.getByText('2');
    expect(cell.getAttribute('title')).toBe('a@example.com, b@example.com');
  });

  it('shows 0 when no Annotator is listed', () => {
    render(<AnnotatorsCell eligible={[]} />, { wrapper: English });
    expect(screen.getByText('0').getAttribute('title')).toBe('No Annotators listed');
  });

  it('treats a missing list as none listed', () => {
    render(<AnnotatorsCell eligible={null} />, { wrapper: English });
    expect(screen.getByText('0')).toBeTruthy();
  });
});
