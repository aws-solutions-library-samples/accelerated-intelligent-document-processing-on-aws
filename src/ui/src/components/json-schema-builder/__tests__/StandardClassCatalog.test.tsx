// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Import Standard Class list of the schema builder, in English and under `fr-CA` with a
 * marked catalog. The bundled catalog is replaced by three small classes: class names, their
 * descriptions and attribute names are data and stay as stored.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../data/standard-classes.json', () => ({
  default: {
    classes: [
      {
        schema: {
          $id: 'Invoice',
          properties: {
            number: { type: 'string', description: 'Invoice number' },
            lines: { type: 'array' },
            buyer: { $ref: '#/$defs/Party' },
          },
        },
        metadata: { description: 'A bill', attributeCount: 3, hasListTypes: true, hasNestedTypes: true },
      },
      {
        schema: { $id: 'Receipt', properties: { total: { type: 'number' } } },
        metadata: { description: '', attributeCount: 1, hasListTypes: false, hasNestedTypes: false },
      },
      {
        schema: { $id: 'Memo', properties: {} },
        metadata: { description: '', attributeCount: 0, hasListTypes: false, hasNestedTypes: false },
      },
    ],
  },
}));

import StandardClassCatalog from '../StandardClassCatalog';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const english = (existing: string[] = []) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <StandardClassCatalog onImport={vi.fn()} existingClassNames={existing} onCancel={vi.fn()} />
    </IntlProvider>,
  );

describe('StandardClassCatalog in English', () => {
  it('words the summary of each class, with the plural of the attribute count', () => {
    english();
    expect(screen.getByText('3 attributes · lists · nested')).toBeInTheDocument();
    expect(screen.getByText('1 attribute')).toBeInTheDocument();
    expect(screen.getByText('0 attributes')).toBeInTheDocument();
  });

  it('counts the ticked classes on the import button and warns about a duplicate', () => {
    english(['invoice']);
    expect(screen.getByRole('button', { name: 'Import Selected (0)' })).toBeDisabled();
    expect(screen.getByText('Duplicate')).toBeInTheDocument();
    expect(screen.getByText('A class with this name already exists. Importing will add a duplicate.')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('checkbox')[0]);
    expect(screen.getByRole('button', { name: 'Import Selected (1)' })).toBeEnabled();
  });

  it('says when the search matches nothing, and keeps the labels it always had', () => {
    english();
    expect(screen.getByPlaceholderText('Search standard classes...')).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('Search standard classes...'), { target: { value: 'zzz' } });
    expect(screen.getByText('No standard classes match your search.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
  });

  it('shows the preview types as stored, and a reference as object ($ref)', () => {
    english();
    for (const text of ['Attribute', 'Type', 'Description']) expect(screen.getAllByText(text).length).toBeGreaterThan(0);
    expect(screen.getAllByText('object ($ref)')).toHaveLength(1);
    expect(screen.getAllByText('array')).toHaveLength(1);
  });
});

describe('StandardClassCatalog under fr-CA', () => {
  it('shows only catalog text', async () => {
    const { container } = renderWithIntl(<StandardClassCatalog onImport={vi.fn()} existingClassNames={['Receipt']} onCancel={vi.fn()} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await screen.findByText('⟦Duplicate⟧');
    expect(
      textOutsideCatalog(container, {
        allowed: [
          // Class ids, descriptions and attribute names of the fixture catalog (data), and the JSON Schema types as stored.
          'Invoice',
          'Receipt',
          'Memo',
          'A bill',
          'Invoice number',
          'number',
          'lines',
          'buyer',
          'total',
          'string',
          'array',
          // The information sign (a symbol, not text) in front of the note.
          'ℹ',
        ],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
    expect(screen.getByText('⟦object ($ref)⟧')).toBeInTheDocument();
    expect(screen.getByText(/⟦ attributes⟧.*⟦lists⟧/)).toBeTruthy();
  });
});
