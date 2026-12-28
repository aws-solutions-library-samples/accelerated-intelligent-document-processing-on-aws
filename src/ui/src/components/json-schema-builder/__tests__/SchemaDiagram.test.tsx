// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The schema diagram of the schema builder preview, in English: its legend, notices, the types
 * written in the class boxes and the "more" row of a long class.
 */
import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});
import SchemaDiagram from '../SchemaDiagram';

const wrap = (ui: React.ReactElement) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      {ui}
    </IntlProvider>,
  );

const cls = (id: string, properties: Record<string, { type?: string; items?: { $ref?: string; type?: string } }>, docType = false) => ({
  id,
  name: id,
  ...(docType ? { 'x-aws-idp-document-type': id } : {}),
  attributes: { properties, required: [] as string[] },
});

describe('SchemaDiagram in English', () => {
  it('asks for classes when there are none', () => {
    wrap(<SchemaDiagram classes={[]} />);
    expect(screen.getByText('Add classes and attributes to see the entity-relationship diagram.')).toBeInTheDocument();
  });

  it('shows the legend, the notice without relationships and the unreferenced classes', () => {
    wrap(<SchemaDiagram classes={[cls('Invoice', { n: { type: 'string' } }, true), cls('Orphan', {})]} />);
    expect(screen.getByRole('img', { name: 'Schema entity-relationship diagram' })).toBeInTheDocument();
    expect(screen.getByText(/Solid arrow = single object, dashed arrow = array\/list\. Click a class to open it\./)).toBeInTheDocument();
    expect(screen.getByText(/No relationships between classes yet\./)).toBeInTheDocument();
    expect(screen.getByText('Document type')).toBeInTheDocument();
    expect(screen.getByText('Shared class')).toBeInTheDocument();
    expect(screen.getByText('Unreferenced shared classes: Orphan')).toBeInTheDocument();
  });

  it('writes the type of list attributes and the row of the attributes it does not show', () => {
    const many = Object.fromEntries(Array.from({ length: 14 }, (_, i) => [`field${i}`, { type: 'string' }]));
    wrap(
      <SchemaDiagram
        classes={[
          cls(
            'Invoice',
            {
              ...many,
              a: { type: 'array', items: { $ref: '#/$defs/Line' } },
              b: { type: 'array', items: { type: 'number' } },
              c: { type: 'array' },
            },
            true,
          ),
          cls('Line', {}),
        ]}
      />,
    );
    // The row is cut at 12 attributes: 17 in all, so 5 are not shown.
    expect(screen.getByText('… +5 more')).toBeInTheDocument();
  });

  it('writes the array types of the rows it shows', () => {
    wrap(
      <SchemaDiagram
        classes={[
          cls(
            'Invoice',
            {
              a: { type: 'array', items: { $ref: '#/$defs/Line' } },
              b: { type: 'array', items: { type: 'number' } },
              c: { type: 'array' },
            },
            true,
          ),
          cls('Line', {}),
        ]}
      />,
    );
    expect(screen.getByText('array[Line]')).toBeInTheDocument();
    expect(screen.getByText('array[number]')).toBeInTheDocument();
    expect(screen.getByText('array[item]')).toBeInTheDocument();
    expect(screen.queryByText(/No relationships/)).not.toBeInTheDocument();
  });
});

describe('SchemaDiagram under fr-CA', () => {
  it('shows only catalog text in the legend, the boxes and the notices', async () => {
    const many = Object.fromEntries(Array.from({ length: 14 }, (_, i) => [`f${i}`, { type: 'string' }]));
    const { container } = renderWithIntl(
      <SchemaDiagram
        classes={[
          cls('Invoice', { a: { type: 'array' }, b: { type: 'array', items: { type: 'number' } }, ...many }, true),
          cls('Orphan', {}),
        ]}
      />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    await screen.findByText(/⟦Document type⟧/);
    expect(screen.getByText('⟦… +⟧4⟦ more⟧')).toBeInTheDocument();
    expect(screen.getByText('⟦array[item]⟧')).toBeInTheDocument();
    expect(
      textOutsideCatalog(container, {
        // Class names, attribute names and JSON Schema types as stored, the legend's $ref keyword, and Cloudscape's own French name of the alert's information icon.
        allowed: ['Invoice', 'Orphan', 'a', 'b', 'string', 'number', 'array[', ']', '$ref', 'Informations', ...Object.keys(many)],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
  });
});
