// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Component tests for the attribute mappings section (#1851).
 *
 * The transport is mocked at `client-shim`, so the real hook runs and the
 * assertions are about what reaches the wire: the value is sent as JSON of the
 * type the admin chose (values are typed), a value is rendered as text, a server
 * refusal is shown verbatim, and a delete names the mapping's key and typed value.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { screen, waitFor, fireEvent, within } from '@testing-library/react';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import AttributeMappingsSection from '../AttributeMappingsSection';

const MAPPINGS = [
  { attributeKey: 'document_type', attributeValue: '"<b>bordereau</b>"', configProfile: 'bordereaux', enabled: true },
  { attributeKey: 'tier', attributeValue: '1', configProfile: 'gold', enabled: false },
];

let putResponse: Record<string, unknown> = { success: true };

const routeGraphql = ({ query }: { query: string }) => {
  if (query.includes('listConfigAttributeMappings')) {
    return Promise.resolve({ data: { listConfigAttributeMappings: { success: true, mappings: MAPPINGS } } });
  }
  if (query.includes('putConfigAttributeMapping')) {
    return Promise.resolve({ data: { putConfigAttributeMapping: putResponse } });
  }
  if (query.includes('deleteConfigAttributeMapping')) {
    return Promise.resolve({ data: { deleteConfigAttributeMapping: { success: true } } });
  }
  return Promise.resolve({ data: {} });
};

const callsFor = (field: string) => mockGraphql.mock.calls.filter(([args]) => String(args.query).includes(field));

/** The form's text inputs, in order: key, value, profile, description. */
const formInputs = (): HTMLInputElement[] => {
  const modal = screen.getByText('Attribute key').closest('[role="dialog"]') as HTMLElement;
  return within(modal).getAllByRole('textbox') as HTMLInputElement[];
};

describe('AttributeMappingsSection', () => {
  beforeEach(() => {
    putResponse = { success: true };
    mockGraphql.mockReset();
    mockGraphql.mockImplementation(routeGraphql);
  });

  it('lists mappings with values as plain text', async () => {
    renderWithIntl(<AttributeMappingsSection />);
    // The markup in the value is shown as text, not rendered.
    expect(await screen.findByText('<b>bordereau</b>')).toBeTruthy();
    expect(document.querySelector('b')).toBeNull();
    expect(screen.getByText('1')).toBeTruthy();
    expect(screen.getByText('gold')).toBeTruthy();
  });

  it('sends the value as JSON of the chosen type', async () => {
    renderWithIntl(<AttributeMappingsSection />);
    await screen.findByText('gold');
    fireEvent.click(screen.getByRole('button', { name: 'Add attribute mapping' }));
    await screen.findByText('Attribute key');
    const [key, value, profile] = formInputs();
    fireEvent.change(key, { target: { value: 'account_id' } });
    fireEvent.change(value, { target: { value: '42' } });
    fireEvent.change(profile, { target: { value: 'accounts' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(callsFor('putConfigAttributeMapping')).toHaveLength(1));
    const variables = callsFor('putConfigAttributeMapping')[0][0].variables;
    // Text by default: the string "42", not the number.
    expect(variables).toMatchObject({ attributeKey: 'account_id', attributeValue: '"42"', configProfile: 'accounts' });
  });

  it('shows a server refusal in the open form', async () => {
    putResponse = { success: false, error: { type: 'NotFound', message: "Configuration Profile 'ghost' does not exist" } };
    renderWithIntl(<AttributeMappingsSection />);
    await screen.findByText('gold');
    fireEvent.click(screen.getByRole('button', { name: 'Add attribute mapping' }));
    await screen.findByText('Attribute key');
    const [key, value, profile] = formInputs();
    fireEvent.change(key, { target: { value: 'k' } });
    fireEvent.change(value, { target: { value: 'v' } });
    fireEvent.change(profile, { target: { value: 'ghost' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText("Configuration Profile 'ghost' does not exist")).toBeTruthy();
  });

  it('deletes by key and typed value', async () => {
    renderWithIntl(<AttributeMappingsSection />);
    await screen.findByText('gold');
    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[1]);
    const dialog = await screen.findByText('Delete attribute mapping');
    const modal = dialog.closest('[role="dialog"]') as HTMLElement;
    fireEvent.click(within(modal).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(callsFor('deleteConfigAttributeMapping')).toHaveLength(1));
    expect(callsFor('deleteConfigAttributeMapping')[0][0].variables).toEqual({ attributeKey: 'tier', attributeValue: '1' });
  });
});
