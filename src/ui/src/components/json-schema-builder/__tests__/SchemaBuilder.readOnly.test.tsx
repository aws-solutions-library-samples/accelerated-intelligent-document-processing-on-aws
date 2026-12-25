// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The schema builder of a profile that cannot be saved shows its classes read-only.
 *
 * `default` and the stack-managed profiles cannot be saved in the editor. The Processing
 * Settings tab became read-only there (#3062), but the Document Schema and Policy Schema
 * editors kept every control: classes and attributes could be added, edited, removed,
 * reordered and wiped, and none of it could be kept. With `readOnly` every input is
 * read-only (still focusable and announced), those controls are not offered, a change
 * goes nowhere, and selecting, expanding, previewing and exporting still work.
 */

import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';
import { describe, expect, it, vi } from 'vitest';
import type { ComponentProps } from 'react';

import SchemaBuilder from '../SchemaBuilder';
import { X_AWS_IDP_DOCUMENT_TYPE, X_AWS_IDP_EXAMPLES } from '../../../constants/schemaConstants';

type BuilderSchema = NonNullable<ComponentProps<typeof SchemaBuilder>['initialSchema']>;

const schema = (): BuilderSchema =>
  [
    {
      id: 'class-invoice',
      name: 'Invoice',
      description: 'An invoice',
      [X_AWS_IDP_DOCUMENT_TYPE]: true,
      [X_AWS_IDP_EXAMPLES]: [{ id: 'ex-1', name: 'First example', 'x-aws-idp-class-prompt': 'An invoice page' }],
      attributes: {
        type: 'object',
        properties: {
          InvoiceNumber: { type: 'string', description: 'The number' },
          Vendor: {
            type: 'object',
            description: 'Who sent it',
            properties: { VendorName: { type: 'string', description: 'The vendor name' } },
          },
        },
        required: ['InvoiceNumber'],
      },
    },
  ] as unknown as BuilderSchema;

const renderBuilder = (readOnly: boolean, isRuleSchema = false) => {
  const onChange = vi.fn();
  render(<SchemaBuilder initialSchema={schema()} onChange={onChange} readOnly={readOnly} isRuleSchema={isRuleSchema} />);
  /** Whether any onChange call reported the schema as edited. */
  const editedReported = (): boolean => onChange.mock.calls.some(([, isDirty]) => isDirty === true);
  return { onChange, editedReported };
};

const selectClass = (): void => {
  fireEvent.click(screen.getAllByText('Invoice')[0]);
};

describe('SchemaBuilder readOnly', () => {
  it('offers no control that adds, edits, removes or wipes classes', () => {
    renderBuilder(true);

    expect(screen.queryByRole('button', { name: 'Add Class' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add Attribute' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Wipe All' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit Invoice' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete Invoice' })).toBeNull();
    // Looking at the schema still works.
    expect(screen.getByRole('button', { name: /Show Preview/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Export' })).toBeInTheDocument();
  });

  it('shows the class settings read-only, and a change goes nowhere', () => {
    const { editedReported } = renderBuilder(true);
    selectClass();

    const description = screen.getByDisplayValue('An invoice');
    expect(description).toHaveAttribute('readonly');
    fireEvent.change(description, { target: { value: 'Changed' } });

    const docType = screen.getByRole('checkbox', { name: /This is a document type/ });
    expect(docType).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(docType);

    // The few-shot examples list: no add or remove, the fields read-only once expanded.
    expect(screen.queryByRole('button', { name: 'Add Example' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add Page Type' })).toBeNull();
    fireEvent.click(screen.getByText('First example'));
    expect(screen.getByDisplayValue('An invoice page')).toHaveAttribute('readonly');

    expect(screen.getByDisplayValue('An invoice')).toBeInTheDocument();
    expect(editedReported()).toBe(false);
  });

  it('shows attributes without drag handles or remove buttons, and keeps expand working', async () => {
    const user = userEvent.setup();
    const { editedReported } = renderBuilder(true);
    selectClass();

    expect(screen.queryByRole('button', { name: 'Remove InvoiceNumber' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Remove Vendor' })).toBeNull();
    expect(document.querySelector('[aria-roledescription="sortable"]')).toBeNull();

    // Expanding a nested object still previews its content.
    await user.click(screen.getByRole('button', { name: 'Expand details' }));
    expect(screen.getByText('VendorName')).toBeInTheDocument();

    // The attribute's own settings are read-only, and editing them changes nothing.
    await user.click(screen.getByText('InvoiceNumber'));
    const name = screen.getByDisplayValue('InvoiceNumber');
    expect(name).toHaveAttribute('readonly');
    fireEvent.change(name, { target: { value: 'Renamed' } });
    fireEvent.blur(name);
    const attributeDescription = screen.getByDisplayValue('The number');
    expect(attributeDescription).toHaveAttribute('readonly');
    fireEvent.change(attributeDescription, { target: { value: 'Changed' } });
    expect(screen.getByRole('checkbox', { name: /Required field/ })).toHaveAttribute('aria-disabled', 'true');

    expect(screen.getAllByText('InvoiceNumber').length).toBeGreaterThan(0);
    expect(screen.queryByText('Renamed')).toBeNull();
    expect(editedReported()).toBe(false);
  });

  it('says how to read the list rather than how to reorder it', () => {
    renderBuilder(true);
    selectClass();
    expect(screen.getByText(/Click an attribute to view its properties/)).toBeInTheDocument();
    expect(screen.queryByText(/Use the drag handle to reorder/)).toBeNull();
  });

  it('applies to the Policy Schema editor too', () => {
    renderBuilder(true, true);
    expect(screen.queryByRole('button', { name: 'Add Policy Class' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Add Rule' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Wipe All' })).toBeNull();
  });

  it('leaves an editable profile editable', () => {
    const { editedReported } = renderBuilder(false);

    // The closed dialogs hold buttons of the same names, so count rather than get one.
    expect(screen.getAllByRole('button', { name: 'Add Class' }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole('button', { name: 'Wipe All' }).length).toBeGreaterThan(0);
    selectClass();
    expect(screen.getByRole('button', { name: 'Remove InvoiceNumber' })).toBeInTheDocument();
    const description = screen.getByDisplayValue('An invoice');
    expect(description).not.toHaveAttribute('readonly');
    fireEvent.change(description, { target: { value: 'Changed' } });
    expect(editedReported()).toBe(true);
  });
});

describe('SchemaBuilder readOnly class cards', () => {
  it('keeps a class card selectable', () => {
    renderBuilder(true);
    const card = document.querySelector('[data-schema-class-id="class-invoice"]') as HTMLElement;
    fireEvent.click(card);
    expect(within(card).getByText('Invoice')).toBeInTheDocument();
    expect(screen.getByText(/Class Inspector: Invoice/)).toBeInTheDocument();
  });
});
