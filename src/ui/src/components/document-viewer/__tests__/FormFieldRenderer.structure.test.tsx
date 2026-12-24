// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The structure controls name the section's own fields as their heading reads, in the
 * user's language, never by the renderer's internal root key (#1325).
 */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import FormFieldRenderer from '../FormFieldRenderer';

const SCHEMA = { $id: 'Invoice', type: 'object', properties: { InvoiceNumber: { type: 'string' } } };
const STRUCTURE = { schema: SCHEMA, addItem: vi.fn(), removeItem: vi.fn(), addField: vi.fn(), fill: vi.fn() };
const FRENCH = {
  'documents.formField.rootHeading': 'Données du document',
  'documents.formField.fillFields': 'Ajouter ses champs',
  'documents.formField.fillFieldsAriaLabel': 'Ajouter les champs de {label}',
};

describe('FormFieldRenderer structure controls', () => {
  it('names an empty section by its translated heading', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FRENCH}>
        <FormFieldRenderer
          fieldKey="Document Data"
          value={null}
          onChange={vi.fn()}
          isReadOnly={false}
          path={[]}
          structureEditing={STRUCTURE}
        />
      </IntlProvider>,
    );
    expect(screen.getByRole('button', { name: 'Ajouter les champs de Données du document' })).toBeInTheDocument();
  });
});
