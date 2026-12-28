// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The attribute list of the schema builder (SchemaCanvas) under `fr-CA` with a marked catalog: the
 * heading, badges, empty states, nested content and the drag and drop screen reader text all come
 * from the catalog. Attribute and rule names, JSON Schema types and keywords are data and stay as stored.
 */
import React from 'react';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import SchemaCanvas from '../SchemaCanvas';
import { dragHandle, listenToAnnouncements, stubItemRects } from './schemaCanvasTestUtils';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const FIXTURE_DATA = [
  // Attribute and rule names, as stored.
  'Alpha',
  'Beta',
  'Gamma',
  'Flags',
  'Pick',
  'Cond',
  // JSON Schema type names and keywords shown as they are stored.
  'string',
  'object',
  'oneOf',
  'if/then',
];

const props = (over: Partial<React.ComponentProps<typeof SchemaCanvas>> = {}): React.ComponentProps<typeof SchemaCanvas> => ({
  selectedClass: {
    name: 'Invoice',
    attributes: {
      properties: {
        Alpha: { type: 'string', description: 'Stored description' },
        Flags: { type: 'string', readOnly: true, writeOnly: true, deprecated: true, const: 'x', enum: ['x'] },
        Pick: { oneOf: [{ type: 'string' }, { type: 'string' }] },
        Cond: { if: { type: 'string' }, else: {} },
        Beta: { type: 'array', items: { type: 'object', properties: { Gamma: { type: 'string' } } } },
      },
      required: ['Alpha'],
    },
  },
  onSelectAttribute: vi.fn(),
  onRemoveAttribute: vi.fn(),
  onReorder: vi.fn(),
  ...over,
});

let restore: () => void = () => undefined;
beforeEach(() => {
  restore = stubItemRects();
});
afterEach(() => {
  restore();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const ALLOWED = [...FIXTURE_DATA, 'Stored description'];

describe('SchemaCanvas under fr-CA', () => {
  it('shows only catalog text in the list, its badges and its expanded content', async () => {
    const { container } = renderWithIntl(<SchemaCanvas {...props()} />, FR_CA);
    await screen.findByText(/⟦Attributes \(⟧5⟦\)⟧/);
    for (const button of screen.getAllByRole('button', { name: /⟦Expand details⟧/ })) fireEvent.click(button);
    await screen.findByText(/⟦Conditional:⟧/);
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
    expect(screen.getByText(/2⟦ schemas⟧/)).toBeInTheDocument();
    expect(screen.getAllByText('⟦required⟧').length).toBeGreaterThan(0);
  });

  it('shows only catalog text for the Policy Schema tab, empty and without a class', async () => {
    const { container, unmount } = renderWithIntl(
      <SchemaCanvas
        {...props({ isRuleSchema: true, selectedClass: { name: 'Rules', attributes: { properties: {} } }, onAddAttribute: vi.fn() })}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦No rules defined yet.⟧/);
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
    unmount();
    const none = renderWithIntl(<SchemaCanvas {...props({ selectedClass: null })} />, FR_CA);
    await screen.findByText('⟦No Class Selected⟧');
    expect(textOutsideCatalog(none.container, { allowed: ALLOWED })).toEqual([]);
  });

  it('reads the drag and drop instructions and announcements from the catalog', async () => {
    const { container } = renderWithIntl(<SchemaCanvas {...props()} />, FR_CA);
    await screen.findByText(/⟦Attributes \(⟧5⟦\)⟧/);
    const handle = dragHandle('Alpha');
    const instructions = document.getElementById(handle.getAttribute('aria-describedby')!)!;
    expect(instructions.textContent).toMatch(/^⟦To pick up an attribute,.*⟧$/);
    const heard = listenToAnnouncements();
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ', code: 'Space' });
    await waitFor(() => expect(heard().length).toBeGreaterThan(0));
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'ArrowDown', code: 'ArrowDown' });
    await waitFor(() => expect(heard().some((t) => t.includes('position ⟧2⟦ of ⟧5'))).toBe(true));
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape', code: 'Escape' });
    await waitFor(() => expect(heard().some((t) => t.startsWith('⟦Move cancelled. Attribute ⟧Alpha'))).toBe(true));
    // Everything dnd-kit renders inline: its hidden instructions and its live region.
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
    for (const text of heard())
      expect(
        textOutsideCatalog(document.createRange().createContextualFragment(`<p>${text}</p>`).firstElementChild!, { allowed: ALLOWED }),
      ).toEqual([]);
  });
});
