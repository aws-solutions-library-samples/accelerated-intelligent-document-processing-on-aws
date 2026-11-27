// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The warning a list shows when its next page is refused, with the one action that
 * helps: load the list again from the start.
 */

import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { IntlProvider } from 'react-intl';

import ListRestartAlert from '../ListRestartAlert';

const wrapper = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

describe('ListRestartAlert', () => {
  it('says the rest of the list cannot be loaded and offers to load it from the start', async () => {
    const onRestart = vi.fn();
    render(<ListRestartAlert onRestart={onRestart} />, { wrapper });

    expect(screen.getByText('The rest of this list can no longer be loaded.')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Load from the start' }));
    expect(onRestart).toHaveBeenCalledTimes(1);
  });

  it('is reachable and operable from the keyboard', async () => {
    const onRestart = vi.fn();
    render(<ListRestartAlert onRestart={onRestart} />, { wrapper });

    await userEvent.tab();
    const button = screen.getByRole('button', { name: 'Load from the start' });
    expect(document.activeElement).toBe(button);
    await userEvent.keyboard('{Enter}');
    expect(onRestart).toHaveBeenCalledTimes(1);
  });
});
