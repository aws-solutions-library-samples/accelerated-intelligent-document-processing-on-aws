// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The constraint panels of the attribute inspector, and the few-shot examples and page types editors of
 * a document class, under `fr-CA` with a marked catalog: every heading, label, help text, placeholder,
 * option and accessible label comes from the catalog. Attribute, class and example names, and sample
 * values typed by the test, are data and stay as stored.
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import ArrayConstraints from '../constraints/ArrayConstraints';
import ContainsSchemaBuilder from '../constraints/ContainsSchemaBuilder';
import ExamplesEditor from '../constraints/ExamplesEditor';
import MetadataFields from '../constraints/MetadataFields';
import NumberConstraints from '../constraints/NumberConstraints';
import ObjectConstraints from '../constraints/ObjectConstraints';
import PageTypesEditor from '../constraints/PageTypesEditor';
import ValueConstraints from '../constraints/ValueConstraints';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

/** Text the tests expect unmarked: fixture data. */
const FIXTURE_DATA = [
  // Class and attribute names, and sample values, as stored.
  'Address',
  'Invoice',
  'Status',
  'approved',
  'pending',
  'rejected',
  'Invoice Example 7',
  'Account Summary',
  'AccountSummary',
  'PageType3',
  // The sample JSON that follows the first line of the extraction prompt placeholder.
  '{\n  "invoiceNumber": "INV-2024-001",\n  "date": "2024-01-15",\n  "total": 1250.00\n}',
  // Cloudscape's own French built-ins: the information alert's icon label and the selected option's note.
  'Sélectionné',
  'Informations',
  'Information',
];

/** The JSON of a schema as the preview and custom fields show it: data, not catalog text. */
const json = (value: unknown) => JSON.stringify(value, null, 2);

const classes = [
  { name: 'Address', id: 'class-Address', description: 'A postal address' },
  { name: 'Invoice', id: 'class-Invoice' },
];

const REF_SCHEMA = { $ref: '#/$defs/Address' };

describe('ArrayConstraints under fr-CA', () => {
  it('shows only catalog text, with the pattern matching section open in every mode', async () => {
    const { container } = renderWithIntl(
      <ArrayConstraints
        attribute={{ type: 'array', contains: REF_SCHEMA, minContains: 1 }}
        onUpdate={vi.fn()}
        availableClasses={classes}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Array Constraints⟧/);
    // The advanced section is collapsed: open it.
    const section = createWrapper(container).findExpandableSection()!;
    act(() => section.findHeader().click());
    await screen.findByText(/⟦Contains Validation Mode⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, json(REF_SCHEMA)], attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('ContainsSchemaBuilder under fr-CA', () => {
  it('marks the modes, the class picker and its descriptions', async () => {
    const { container } = renderWithIntl(
      <ContainsSchemaBuilder containsSchema={REF_SCHEMA} onChange={vi.fn()} availableClasses={classes} />,
      FR_CA,
    );
    await screen.findByText(/⟦Select Class⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, json(REF_SCHEMA)] })).toEqual([]);
    const select = createWrapper(container).findSelect()!;
    act(() => select.openDropdown());
    expect(select.findDropdown().findOptions()).toHaveLength(2);
    // The class without a description gets the generated one, from the catalog.
    expect(select.findDropdown().getElement().textContent).toContain('⟦Reference ');
    expect(textOutsideCatalog(select.findDropdown().getElement(), { allowed: [...FIXTURE_DATA, 'A postal address'] })).toEqual([]);
  });

  it('marks the property mode, its Condition drop-down and the enum variant of the Value field', async () => {
    const schema = { type: 'object', properties: { Status: { enum: ['approved', 'pending'] } }, required: ['Status'] };
    const { container } = renderWithIntl(
      <ContainsSchemaBuilder containsSchema={schema} onChange={vi.fn()} availableClasses={classes} />,
      FR_CA,
    );
    await screen.findByText(/⟦Property Name⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, json(schema)] })).toEqual([]);
    // The condition detected from the schema is kept by value, so its label is the catalog's.
    const select = createWrapper(container).findSelect()!;
    expect(select.findTrigger().getElement().textContent).toContain('⟦One of (enum)⟧');
    act(() => select.openDropdown());
    const options = select.findDropdown().findOptions();
    expect(options).toHaveLength(5);
    expect(textOutsideCatalog(select.findDropdown().getElement(), { allowed: FIXTURE_DATA })).toEqual([]);
    expect(container.querySelector('input[placeholder="⟦e.g., approved, pending, rejected⟧"]')).not.toBeNull();
  });

  it('marks the custom mode', async () => {
    const schema = { type: 'object', properties: { a: {}, b: {} } };
    const { container } = renderWithIntl(<ContainsSchemaBuilder containsSchema={schema} onChange={vi.fn()} availableClasses={[]} />, FR_CA);
    await screen.findByText(/⟦Custom Contains Schema⟧/);
    // The textareas hold the stored schema, and the placeholder is a JSON document: data.
    const placeholder = '{"type": "object", "properties": {"Status": {"const": "approved"}}}';
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, json(schema), placeholder] })).toEqual([]);
    const preview = createWrapper(container).findExpandableSection()!;
    expect(preview.findHeader().getElement().textContent).toBe('⟦Preview Generated Schema⟧');
  });
});

describe('NumberConstraints, ObjectConstraints and MetadataFields under fr-CA', () => {
  it('marks the number constraints', async () => {
    const { container } = renderWithIntl(<NumberConstraints attribute={{ type: 'number' }} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Number Constraints⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('marks the object constraints', async () => {
    const { container } = renderWithIntl(<ObjectConstraints attribute={{ type: 'object' }} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Object Constraints⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('marks the metadata fields', async () => {
    const { container } = renderWithIntl(<MetadataFields attribute={{ type: 'string' }} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Default Value⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });
});

describe('ValueConstraints under fr-CA', () => {
  it.each([
    ['a text attribute', { type: 'string' }, '⟦e.g., active⟧', '⟦e.g., active, pending, completed⟧'],
    ['a number attribute', { type: 'number' }, '⟦e.g., 42⟧', '⟦e.g., 1, 2, 3⟧'],
    ['a boolean attribute', { type: 'boolean' }, '⟦e.g., true⟧', '⟦e.g., true, false⟧'],
  ])('marks the examples of %s', async (_name, attribute, constExample, enumExample) => {
    const { container } = renderWithIntl(<ValueConstraints attribute={attribute} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Value Constraints \(JSON Schema\)⟧/);
    expect(container.querySelector(`input[placeholder="${constExample}"]`)).not.toBeNull();
    expect(container.querySelector(`input[placeholder="${enumExample}"]`)).not.toBeNull();
    // The hints under the fields carry the example inside the catalog text.
    expect(container.textContent).toContain(`⟦Example: ⟧${constExample}`);
    expect(textOutsideCatalog(container, { allowed: [constExample, enumExample] })).toEqual([]);
  });

  it('marks the value tokens, their dismiss labels and the clear button, for a list of simple items', async () => {
    const { container } = renderWithIntl(
      <ValueConstraints attribute={{ type: 'array', items: { type: 'string', enum: ['approved', 'pending'] } }} onUpdate={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Clear all enum values⟧/);
    expect(container.textContent).toContain('⟦Allowed values for each item in the array (JSON Schema enum). Comma-separated list.⟧');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(container.querySelector('[aria-label="⟦Remove ⟧approved"]')).not.toBeNull();
  });
});

describe('ExamplesEditor under fr-CA', () => {
  it('marks the empty state', async () => {
    const { container } = renderWithIntl(<ExamplesEditor examples={[]} onChange={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦No examples defined⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('marks an example, open, with its fields, notice and accessible remove label', async () => {
    const examples = [{ id: 'e1', name: 'Invoice Example 7' }, { id: 'e2' }];
    const { container } = renderWithIntl(<ExamplesEditor examples={examples} onChange={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Few-Shot Examples \(⟧2⟦\)⟧/);
    // The unnamed example shows its position, from the catalog.
    expect(container.textContent).toContain('⟦Example ⟧2');
    const sections = createWrapper(container).findAllExpandableSections();
    act(() => sections[0].findHeader().click());
    await screen.findAllByText(/⟦Example Name⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(container.querySelectorAll('[aria-label="⟦Remove example⟧"]')).toHaveLength(2);
  });
});

describe('PageTypesEditor under fr-CA', () => {
  it('marks the empty state', async () => {
    const { container } = renderWithIntl(<PageTypesEditor pageTypes={[]} onChange={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦No page types defined⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('marks a page type, open, with its fields and accessible remove label', async () => {
    const pageTypes = [
      { id: 'p1', name: 'AccountSummary', description: 'Account Summary' },
      { id: 'p2', name: '' },
    ];
    const { container } = renderWithIntl(<PageTypesEditor pageTypes={pageTypes} onChange={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Page Types \(⟧2⟦\)⟧/);
    expect(container.textContent).toContain('⟦Page Type ⟧2');
    act(() => createWrapper(container).findAllExpandableSections()[0].findHeader().click());
    await screen.findAllByText(/⟦Page Content Regex⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
    expect(container.querySelectorAll('[aria-label="⟦Remove page type⟧"]')).toHaveLength(2);
  });
});

describe('the names a new example and a new page type are stored with', () => {
  it('names a new example in the language of the user who adds it, from the catalog', async () => {
    const onChange = vi.fn();
    renderWithIntl(<ExamplesEditor examples={[{ id: 'e1' }, { id: 'e2' }]} onChange={onChange} />, FR_CA);
    const add = await screen.findByRole('button', { name: /⟦Add Example⟧/ });
    act(() => add.click());
    expect(onChange.mock.calls[0][0][2].name).toBe('⟦Example ⟧3');
  });

  it('names a new page type with a key that stays English, whatever the language', async () => {
    const onChange = vi.fn();
    renderWithIntl(<PageTypesEditor pageTypes={[{ id: 'p1', name: 'AccountSummary' }]} onChange={onChange} />, FR_CA);
    const add = await screen.findByRole('button', { name: /⟦Add Page Type⟧/ });
    act(() => add.click());
    expect(onChange.mock.calls[0][0][1].name).toBe('PageType2');
  });
});
