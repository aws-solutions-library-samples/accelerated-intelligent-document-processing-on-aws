// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * InfoPopover: an info icon that is a real button, so its popover opens by mouse and from
 * the keyboard, and whose click stays with it rather than reaching what contains it (a
 * form field label, a row with its own click handler). The click is stopped outside the
 * Popover; stopping it on the button would leave a control that never opens.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import InfoPopover from '../InfoPopover';

const TEXT = 'Reviewers choose one of these when they complete a review.';

describe('InfoPopover', () => {
  it('is an info button named by its aria label, closed at first', () => {
    render(<InfoPopover content={TEXT} ariaLabel="About accepted reasons" />);
    const button = screen.getByRole('button', { name: 'About accepted reasons' });
    expect(button.tagName).toBe('BUTTON');
    expect(screen.queryByText(TEXT)).toBeNull();
  });

  it('opens from the keyboard', async () => {
    render(<InfoPopover content={TEXT} ariaLabel="About accepted reasons" header="Accepted reasons" />);
    screen.getByRole('button', { name: 'About accepted reasons' }).focus();
    await userEvent.keyboard('{Enter}');
    const popover = createWrapper(document.body).findPopover()!;
    expect(popover.findContent()!.getElement().textContent).toBe(TEXT);
    expect(popover.findHeader()!.getElement().textContent).toBe('Accepted reasons');
  });

  it('click does not bubble', async () => {
    const outer = vi.fn();
    render(
      // eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions
      <div onClick={outer}>
        <InfoPopover content={TEXT} ariaLabel="About accepted reasons" />
      </div>,
    );
    await userEvent.click(screen.getByRole('button', { name: 'About accepted reasons' }));
    // The popover opened, and the container's own click handler never ran.
    expect(screen.getByText(TEXT)).toBeInTheDocument();
    expect(outer).not.toHaveBeenCalled();
  });
});
