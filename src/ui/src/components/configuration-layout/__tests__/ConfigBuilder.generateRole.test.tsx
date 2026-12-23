// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Document Schema tab's Generate test set button follows the groups the Test Set
 * Generator's API admits for generation, Admin and Author (`canWrite`). For anyone else
 * it is disabled and says why, rather than opening a form the API refuses.
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

const role = { isAdmin: false, canWrite: false, loading: false };
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: true }) }));
vi.mock('../../json-schema-builder/SchemaBuilder', () => ({ default: () => null }));

import ConfigBuilder from '../ConfigBuilder';

const generateButton = () => {
  render(
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder schema={{ type: 'object', properties: {} }} formValues={{}} activeTabId="extraction-schema" onTabChange={vi.fn()} />
      </MemoryRouter>
    </IntlProvider>,
  );
  return createWrapper(document.body)
    .findAllButtons()
    .find((button) => button.getElement().textContent?.startsWith('Generate test set'));
};

describe('the Document Schema Generate test set button', () => {
  beforeEach(() => {
    Object.assign(role, { isAdmin: false, canWrite: false, loading: false });
  });

  it('is enabled for a user who can write', () => {
    Object.assign(role, { canWrite: true });
    const button = generateButton();
    expect(button).toBeDefined();
    expect(button!.isDisabled()).toBe(false);
  });

  it('is disabled for a user who cannot write, and says why', () => {
    const button = generateButton();
    expect(button).toBeDefined();
    expect(button!.isDisabled()).toBe(true);
    act(() => button!.focus());
    expect(button!.findDisabledReason()?.getElement().textContent).toBe('Generating a test set is available to Admins and Authors.');
  });
});
