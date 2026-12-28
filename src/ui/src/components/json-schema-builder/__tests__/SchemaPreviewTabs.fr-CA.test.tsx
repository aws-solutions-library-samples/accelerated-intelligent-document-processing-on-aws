// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The preview of the schema builder (Diagram, JSON Schema and Statistics tabs) under `fr-CA` with a
 * marked catalog, plus the English plural of the `$defs` notice. Class names, schema ids and
 * JSON Schema types are data and stay as stored. The JSON editor is replaced by a stub that shows
 * its `loading` text as the library does, so the text is checked too.
 */
import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
// Like the library, the stub shows its `loading` prop (default 'Loading...') in place of the editor.
vi.mock('@monaco-editor/react', () => ({
  default: ({ loading = 'Loading...' }: { loading?: string }) => <div data-testid="editor">{loading}</div>,
}));

import SchemaPreviewTabs from '../SchemaPreviewTabs';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const CLASSES = [
  {
    id: 'class-Invoice',
    name: 'Invoice',
    'x-aws-idp-document-type': 'Invoice',
    attributes: {
      properties: {
        number: { type: 'string', pattern: '^A', oneOf: [{}] },
        lines: { type: 'array', items: { $ref: '#/$defs/Line' } },
        gate: { if: { type: 'string' } },
      },
      required: ['number'],
    },
  },
  { id: 'class-Line', name: 'Line', attributes: { properties: {}, required: [] } },
];

const SCHEMAS = [
  { $id: 'Invoice', 'x-aws-idp-document-type': 'Invoice', $defs: { Line: {}, Other: {} } },
  { $id: 'Receipt' },
  { 'x-aws-idp-other': true },
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
// Class names, schema ids and the JSON Schema types as stored.
// Cloudscape's own French name of the information icon of an alert.
const DATA = ['Informations', 'Invoice', 'Receipt', 'Line', 'number', 'lines', 'gate', 'string', 'array', 'array[Line]', 'lines'];

const tab = (name: RegExp) => screen.getByRole('tab', { name });

describe('SchemaPreviewTabs under fr-CA', () => {
  it('shows only catalog text on the Diagram tab', async () => {
    const { container } = renderWithIntl(
      <SchemaPreviewTabs classes={CLASSES as never} selectedClassId="class-Invoice" exportedSchemas={SCHEMAS} />,
      FR_CA,
    );
    await screen.findByText(/⟦Document type⟧/);
    expect(textOutsideCatalog(container, { allowed: [...DATA, 'array[', ']'], attributes: ['aria-label'] })).toEqual([]);
    expect(tab(/⟦Diagram⟧/)).toBeInTheDocument();
  });

  it('shows only catalog text on the JSON Schema tabs of several schemas', async () => {
    const { container } = renderWithIntl(
      <SchemaPreviewTabs classes={CLASSES as never} selectedClassId="class-Invoice" exportedSchemas={SCHEMAS} />,
      FR_CA,
    );
    await screen.findByText(/⟦Document type⟧/);
    // The tab of a schema with neither a document type nor an id is named by its position.
    fireEvent.click(tab(/⟦Schema ⟧3/));
    expect(await screen.findByText(/⟦JSON Schema for document type: ⟧undefined/)).toBeTruthy();
    fireEvent.click(tab(/^Invoice$/));
    expect(await screen.findByText(/2⟦ referenced classes in \$defs⟧/)).toBeTruthy();
    expect(textOutsideCatalog(container, { allowed: [...DATA, 'undefined'], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows only catalog text on the JSON Schema tab of one schema', async () => {
    const { container } = renderWithIntl(
      <SchemaPreviewTabs classes={CLASSES as never} selectedClassId={null} exportedSchemas={SCHEMAS[0]} />,
      FR_CA,
    );
    fireEvent.click(await screen.findByRole('tab', { name: '⟦JSON Schema⟧' }));
    await screen.findByText(/⟦JSON Schema draft 2020-12 representation⟧/);
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows only catalog text on the Statistics tab', async () => {
    const { container } = renderWithIntl(
      <SchemaPreviewTabs classes={CLASSES as never} selectedClassId="class-Invoice" exportedSchemas={null} />,
      FR_CA,
    );
    fireEvent.click(await screen.findByRole('tab', { name: '⟦Statistics⟧' }));
    await screen.findByText(/⟦Attribute Overview⟧/);
    expect(screen.getByText(/⟦Schema complexity and feature usage statistics \(selected class: ⟧Invoice⟦\)⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Total Attributes: ⟧/).textContent).toBe('⟦Total Attributes: ⟧3');
    expect(textOutsideCatalog(container, { allowed: DATA, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('SchemaPreviewTabs $defs notice in English', () => {
  it.each([
    [1, 'This schema includes 1 referenced class in $defs'],
    [2, 'This schema includes 2 referenced classes in $defs'],
  ])('reads %s referenced classes', (count, text) => {
    const $defs = Object.fromEntries(Array.from({ length: count }, (_, i) => [`C${i}`, {}]));
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <SchemaPreviewTabs classes={[]} exportedSchemas={{ $id: 'X', $defs }} />
      </IntlProvider>,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'JSON Schema' }));
    expect(screen.getByText((content) => content.includes(text))).toBeInTheDocument();
  });

  it('shows nothing about $defs when the schema has none, and the document type name in the notice', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <SchemaPreviewTabs classes={[]} exportedSchemas={[{ $id: 'A' }, { $id: 'B', 'x-aws-idp-document-type': 'Bee' }]} />
      </IntlProvider>,
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Bee' }));
    expect(screen.getByText('JSON Schema for document type: Bee')).toBeInTheDocument();
    expect(screen.queryByText(/referenced class/)).not.toBeInTheDocument();
  });
});
