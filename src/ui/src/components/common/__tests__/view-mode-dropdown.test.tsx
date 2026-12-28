// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The shared view switch of the configuration profile page, Pricing and Model Limits:
 * it names the current view, offers exactly the views a page passes, checks the
 * current one, and reports only a change.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

import ViewModeDropdown, { type ViewMode } from '../ViewModeDropdown';

const renderDropdown = (value: ViewMode, modes: ViewMode[], onChange = vi.fn()) => {
  const { container } = render(
    <IntlProvider locale="en" defaultLocale="en">
      <ViewModeDropdown value={value} modes={modes} onChange={onChange} />
    </IntlProvider>,
  );
  const dropdown = createWrapper(container).findButtonDropdown()!;
  return { dropdown, onChange };
};

describe('ViewModeDropdown', () => {
  it('shows the current view as its text and in its accessible name', () => {
    const { dropdown } = renderDropdown('form', ['form', 'json', 'yaml']);

    expect(dropdown.findNativeButton().getElement().textContent).toBe('Form View');
    expect(dropdown.findNativeButton().getElement().getAttribute('aria-label')).toBe('View: Form View');
  });

  it('offers only the views the page passes, in order', () => {
    const { dropdown } = renderDropdown('table', ['table', 'json', 'yaml']);
    act(() => dropdown.openDropdown());

    const items = dropdown.findItems().map((item) => item.getElement().textContent);
    expect(items).toEqual(['Table View', 'JSON View', 'YAML View']);
  });

  it('reports the chosen view', () => {
    const { dropdown, onChange } = renderDropdown('form', ['form', 'json', 'yaml']);
    act(() => dropdown.openDropdown());
    act(() => dropdown.findItemById('yaml')!.click());

    expect(onChange).toHaveBeenCalledWith('yaml');
  });

  it('does not report choosing the view already shown', () => {
    const { dropdown, onChange } = renderDropdown('json', ['form', 'json', 'yaml']);
    act(() => dropdown.openDropdown());
    act(() => dropdown.findItemById('json')!.click());

    expect(onChange).not.toHaveBeenCalled();
  });
});
