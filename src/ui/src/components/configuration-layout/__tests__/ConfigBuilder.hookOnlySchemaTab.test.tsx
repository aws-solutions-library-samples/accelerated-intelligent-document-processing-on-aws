// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Document Schema tab tells the class editor whether the profile being edited is
 * hook-only, from the form's `model_routing.require_lambda_hook`, so its model override
 * pickers (SchemaInspector.hookOnly.test.tsx) follow the setting before it is saved.
 */
import React, { useContext } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

import { HookOnlyProfileContext } from '../../../contexts/hook-only-profile';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));
vi.mock('../../json-schema-builder/SchemaBuilder', () => {
  const SchemaBuilderMock = () => <div data-testid="class-editor">{String(useContext(HookOnlyProfileContext))}</div>;
  return { default: SchemaBuilderMock };
});

import ConfigBuilder from '../ConfigBuilder';

const renderTab = (requireLambdaHook: unknown) =>
  render(
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder
          schema={{ type: 'object', properties: {} }}
          formValues={{ model_routing: { require_lambda_hook: requireLambdaHook } }}
          activeTabId="extraction-schema"
          onTabChange={vi.fn()}
        />
      </MemoryRouter>
    </IntlProvider>,
  );

describe('the Document Schema tab', () => {
  it('tells the class editor the profile is hook-only', () => {
    renderTab(true);
    expect(screen.getByTestId('class-editor').textContent).toBe('true');
  });

  it('tells it the profile is not, when the setting is off', () => {
    renderTab(false);
    expect(screen.getByTestId('class-editor').textContent).toBe('false');
  });
});
