// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Model Limits' view switch is the shared drop-down: Table View by default, and Table,
 * JSON and YAML View offered.
 */

import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('@monaco-editor/react', () => ({ default: () => <div data-testid="raw-editor" /> }));
// Stable objects: the page re-syncs its views whenever the hook returns a new one.
const data = vi.hoisted(() => ({ limits: { model_limits: [] }, defaults: { model_limits: [] }, pricing: { pricing: [] } }));
vi.mock('../../../hooks/use-model-config-limits', () => ({
  default: () => ({
    modelConfigLimits: data.limits,
    defaultModelConfigLimits: data.defaults,
    loading: false,
    refreshing: false,
    error: null,
    fetchModelConfigLimits: vi.fn(),
    updateModelConfigLimits: vi.fn(),
    restoreDefaultModelConfigLimits: vi.fn(),
  }),
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => ({ pricing: data.pricing }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }),
}));

import ModelConfigLimitsLayout from '../ModelConfigLimitsLayout';

describe('Model Limits view switch', () => {
  it('defaults to Table View and offers Table, JSON and YAML View', () => {
    const { container } = render(
      <IntlProvider locale="en" defaultLocale="en">
        <ModelConfigLimitsLayout />
      </IntlProvider>,
    );
    const viewSwitch = createWrapper(container)
      .findAllButtonDropdowns()
      .find((d) => d.findNativeButton().getElement().getAttribute('aria-label')?.startsWith('View: '))!;

    expect(viewSwitch.findNativeButton().getElement().textContent).toBe('Table View');
    act(() => viewSwitch.openDropdown());
    expect(viewSwitch.findItems().map((item) => item.getElement().textContent)).toEqual(['Table View', 'JSON View', 'YAML View']);

    act(() => viewSwitch.findItemById('yaml')!.click());
    expect(viewSwitch.findNativeButton().getElement().textContent).toBe('YAML View');
    expect(container.querySelector('[data-testid="raw-editor"]')).not.toBeNull();
  });
});
