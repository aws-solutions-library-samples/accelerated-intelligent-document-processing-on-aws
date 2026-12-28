// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The class and attribute inspectors of the schema builder under `fr-CA` with a marked catalog: every
 * heading, label, help text, placeholder, option, notice, button and tooltip each view shows comes from
 * the catalog, with the drop-downs open. Class, attribute and property names, the model ids and the
 * stored JSON are data and stay as stored.
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

import SchemaInspector from '../SchemaInspector';
import {
  X_AWS_IDP_DOCUMENT_TYPE,
  X_AWS_IDP_EVALUATION_METHOD,
  X_AWS_IDP_EXAMPLES,
  X_AWS_IDP_EXTRACTION_MODEL,
  X_AWS_IDP_PAGE_TYPES,
  X_AWS_IDP_RULE_JSON,
  X_AWS_IDP_VALIDATION_ENGINE,
} from '../../../constants/schemaConstants';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const RULE_JSON = { sorts: [], assertions: ['(assert (> coverage 0))'] };
const json = (value: unknown) => JSON.stringify(value, null, 2);

/** Text the tests expect unmarked: fixture data and Cloudscape's own French built-ins. */
const FIXTURE_DATA = [
  // Class, attribute, page type and example names, and the model id, as stored.
  'Invoice',
  'Address',
  'Customer',
  'Receipt',
  'invoiceNumber',
  'coverage_ratio',
  'lineItems',
  'items',
  'AccountSummary',
  'Invoice Example 1',
  'Invoice.address',
  'address',
  // JSON Schema type keywords of the items, shown as stored.
  'string',
  'number',
  'us.amazon.nova-pro-v1:0',
  'LambdaHook',
  // The sample JSON that follows the first line of the extraction prompt placeholder.
  '{\n  "invoiceNumber": "INV-2024-001",\n  "date": "2024-01-15",\n  "total": 1250.00\n}',
  // The stored JSON of the rule, and the technical text in code style.
  json(RULE_JSON),
  'GenerateRuleJson',
  // Cloudscape's own French built-ins: alert and form-field error icon labels, the selected option's note
  // and the expandable section's.
  'Informations',
  'Information',
  'Avertissement',
  'Erreur',
  'Sélectionné',
];

const documentClass = (overrides: Record<string, unknown> = {}) => ({
  id: 'class-Invoice',
  name: 'Invoice',
  description: 'An invoice',
  [X_AWS_IDP_DOCUMENT_TYPE]: true,
  attributes: { properties: {}, required: [] },
  ...overrides,
});

const address = { id: 'class-Address', name: 'Address', attributes: { properties: {}, required: [] } };
const customer = {
  id: 'class-Customer',
  name: 'Customer',
  attributes: { properties: { address: { $ref: '#/$defs/Invoice' } }, required: [] },
};

const open = (container: Element, label: RegExp) => {
  const field = createWrapper(container)
    .findAllFormFields()
    .find((f) => label.test(f.findLabel()?.getElement().textContent ?? ''))!;
  const select = field.findControl()!.findSelect()!;
  act(() => select.openDropdown());
  return select.findDropdown().getElement();
};

describe('SchemaInspector class view under fr-CA', () => {
  it('shows only catalog text for a document class with its examples, page types and overrides', async () => {
    const cls = documentClass({
      [X_AWS_IDP_EXTRACTION_MODEL]: 'us.amazon.nova-pro-v1:0',
      [X_AWS_IDP_EXAMPLES]: [{ id: 'e1', name: 'Invoice Example 1' }],
      [X_AWS_IDP_PAGE_TYPES]: [{ id: 'p1', name: 'AccountSummary' }],
    });
    const { container } = renderWithIntl(
      <SchemaInspector selectedClass={cls} availableClasses={[cls, address, customer]} onUpdate={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Class Inspector: ⟧Invoice/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'An invoice'], attributes: ['aria-label'] })).toEqual([]);
    // The usage count and the "used in" button.
    expect(container.textContent).toContain('⟦This class is referenced by ⟧1⟦ attribute⟧');
  });

  it('shows only catalog text in the model override drop-down', async () => {
    const cls = documentClass();
    const { container } = renderWithIntl(<SchemaInspector selectedClass={cls} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Extraction Model Override \(Optional\)⟧/);
    const dropdown = open(container, /Extraction Model Override/);
    // The first option is the global default, from the catalog; the others are model ids, shown as they are.
    const labels = Array.from(dropdown.querySelectorAll('[role="option"]')).map((option) => option.textContent ?? '');
    expect(labels[0]).toContain('⟦(Use global default)⟧');
    expect(labels.slice(1).every((label) => !label.includes('⟦'))).toBe(true);
  });

  it('shows only catalog text for a policy class', async () => {
    const { container } = renderWithIntl(<SchemaInspector selectedClass={documentClass()} onUpdate={vi.fn()} isRuleSchema />, FR_CA);
    await screen.findByText(/⟦Policy Class Properties⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'An invoice'] })).toEqual([]);
  });

  it('shows only catalog text for a class that is not a document type', async () => {
    const { container } = renderWithIntl(
      <SchemaInspector selectedClass={documentClass({ [X_AWS_IDP_DOCUMENT_TYPE]: false })} onUpdate={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Shared Class⟧/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'An invoice'] })).toEqual([]);
  });

  it.each([
    ['one record', {}, /⟦One record⟧/],
    ['wrapping the class', { 'x-aws-idp-multi-instance': true }, /⟦Resulting shape⟧/],
    [
      'wrapping a class that is only a list',
      {
        'x-aws-idp-multi-instance': true,
        attributes: { properties: { items: { type: 'array', items: { type: 'object' } } }, required: [] },
      },
      /⟦Resulting shape⟧/,
    ],
    [
      'designating a list',
      {
        'x-aws-idp-instance-array': 'items',
        attributes: { properties: { items: { type: 'array', items: { type: 'object' } }, other: { type: 'string' } }, required: [] },
      },
      /⟦Record array⟧/,
    ],
    [
      // The Record array error comes from designationProblem, the save gate's own predicate.
      'designating a name that is not a property',
      {
        'x-aws-idp-instance-array': 'missing',
        attributes: { properties: { items: { type: 'array', items: { type: 'object' } }, other: { type: 'string' } }, required: [] },
      },
      /⟦Instance Array names "⟧missing⟦", which is not a property of this class\. Available: ⟧items, other⟦\.⟧/,
    ],
  ])('shows only catalog text for the records-per-section choice: %s', async (_name, overrides, marker) => {
    const { container } = renderWithIntl(<SchemaInspector selectedClass={documentClass(overrides)} onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(marker);
    expect(
      textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'An invoice', 'other', 'missing'], attributes: ['aria-label'] }),
    ).toEqual([]);
  });
});

describe('SchemaInspector attribute view under fr-CA', () => {
  it('shows a hint when nothing is selected', async () => {
    const { container } = renderWithIntl(<SchemaInspector onUpdate={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦No Selection⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text for a text attribute, with the type and the evaluation drop-downs open', async () => {
    const attribute = { type: 'string', description: 'The number', [X_AWS_IDP_EVALUATION_METHOD]: 'FUZZY' };
    const cls = documentClass({ [X_AWS_IDP_PAGE_TYPES]: [{ id: 'p1', name: 'AccountSummary' }] });
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={cls}
        selectedAttribute={attribute}
        selectedAttributeName="invoiceNumber"
        availableClasses={[cls, address]}
        onUpdate={vi.fn()}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Property Inspector: ⟧invoiceNumber/);
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'The number'], attributes: ['aria-label'] })).toEqual([]);

    const types = open(container, /^⟦Type⟧$/);
    expect(textOutsideCatalog(types, { allowed: FIXTURE_DATA })).toEqual([]);
    expect(types.textContent).toContain('⟦String⟧');
    const methods = open(container, /Evaluation Method/);
    expect(textOutsideCatalog(methods, { allowed: FIXTURE_DATA })).toEqual([]);
    expect(methods.textContent).toContain('⟦Fuzzy⟧');
    // The default thresholds show in a placeholder, with the catalog text around the number.
    expect(container.querySelector('input[placeholder="⟦Default: ⟧0.85"]')).not.toBeNull();
  });

  it('shows only catalog text for an object attribute that references a class, and the way to open it', async () => {
    const cls = documentClass();
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={cls}
        selectedAttribute={{ $ref: '#/$defs/Address' }}
        selectedAttributeName="address"
        availableClasses={[cls, address]}
        onUpdate={vi.fn()}
        onNavigateToClass={vi.fn()}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Reference Existing Class \(Optional\)⟧/);
    expect(container.textContent).toContain('⟦Go to ⟧Address⟦ class⟧');
    const dropdown = open(container, /Reference Existing Class/);
    expect(dropdown.textContent).toContain('⟦None (inline properties)⟧');
    expect(textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'address'] })).toEqual([]);
  });

  it('shows only catalog text for a list attribute: item type options, constraints, row key and the Hungarian notice', async () => {
    const cls = documentClass();
    const item = { id: 'class-Line', name: 'Receipt', attributes: { properties: { sku: { type: 'string' } }, required: [] } };
    const attribute = {
      type: 'array',
      items: { $ref: '#/$defs/Receipt' },
      [X_AWS_IDP_EVALUATION_METHOD]: 'HUNGARIAN',
      'x-aws-idp-evaluation-match-threshold': 0.8,
    };
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={cls}
        selectedAttribute={attribute}
        selectedAttributeName="lineItems"
        availableClasses={[cls, item]}
        onUpdate={vi.fn()}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Hungarian Matching⟧/);
    const dropdown = open(container, /Array Item Type/);
    expect(dropdown.textContent).toContain('⟦Simple (⟧string⟦)⟧');
    expect(dropdown.textContent).toContain('⟦Class: ⟧Receipt');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows only catalog text for a list of simple items', async () => {
    const cls = documentClass();
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={cls}
        selectedAttribute={{ type: 'array', items: { type: 'number' } }}
        selectedAttributeName="lineItems"
        availableClasses={[cls]}
        onUpdate={vi.fn()}
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Array Constraints⟧/);
    expect(container.textContent).toContain('⟦Simple (⟧number⟦)⟧');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it.each([
    ['Z3 rule with RuleJSON', { [X_AWS_IDP_VALIDATION_ENGINE]: 'z3', [X_AWS_IDP_RULE_JSON]: RULE_JSON }, /⟦RuleJSON configured⟧/],
    ['Z3 rule without RuleJSON', { [X_AWS_IDP_VALIDATION_ENGINE]: 'z3' }, /⟦Generate RuleJSON⟧/],
    ['LLM rule', { [X_AWS_IDP_VALIDATION_ENGINE]: 'llm' }, /⟦Validation Engine⟧/],
  ])('shows only catalog text for a policy rule: %s', async (_name, extra, marker) => {
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={documentClass()}
        selectedAttribute={{ type: 'string', description: 'Coverage must be positive', ...extra }}
        selectedAttributeName="coverage_ratio"
        onUpdate={vi.fn()}
        isRuleSchema
      />,
      FR_CA,
    );
    await screen.findByText(marker);
    expect(
      textOutsideCatalog(container, { allowed: [...FIXTURE_DATA, 'Coverage must be positive'], attributes: ['aria-label', 'title'] }),
    ).toEqual([]);
    const engines = open(container, /Validation Engine/);
    expect(engines.textContent).toContain('⟦Symbolic (Z3)⟧');
    expect(textOutsideCatalog(engines, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows the tooltip of Generate RuleJSON, and the editor of an existing RuleJSON, from the catalog', async () => {
    const { container } = renderWithIntl(
      <SchemaInspector
        selectedClass={documentClass()}
        selectedAttribute={{ type: 'string', description: 'Coverage must be positive', [X_AWS_IDP_VALIDATION_ENGINE]: 'z3' }}
        selectedAttributeName="coverage_ratio"
        onUpdate={vi.fn()}
        isRuleSchema
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Generate RuleJSON⟧/);
    expect(container.querySelector('[title^="⟦Translates the natural language rule description"]')).not.toBeNull();
  });
});

describe('a language switch in the inspector', () => {
  it('changes the language of the text, of an error shown and of the drop-down options, and writes nothing', async () => {
    const onUpdate = vi.fn();
    const onUpdateClass = vi.fn();
    const view = renderWithIntl(
      <SchemaInspector
        selectedClass={documentClass()}
        selectedAttribute={{ type: 'string', description: '', [X_AWS_IDP_VALIDATION_ENGINE]: 'z3' }}
        selectedAttributeName="coverage_ratio"
        onUpdate={onUpdate}
        onUpdateClass={onUpdateClass}
        isRuleSchema
      />,
      FR_CA,
    );
    await screen.findByText(/⟦Generate RuleJSON⟧/);
    // An error is on screen: the rule has no description.
    act(() => screen.getByRole('button', { name: /⟦Generate RuleJSON⟧/ }).click());
    await screen.findByText('⟦Rule description is required. Add a description first.⟧');
    const typeField = createWrapper(view.container)
      .findAllFormFields()
      .find((f) => /Rule Output Data Type/.test(f.findLabel()?.getElement().textContent ?? ''))!;
    expect(typeField.findControl()!.findSelect()!.findTrigger().getElement().textContent).toContain('⟦String⟧');

    view.setLocale('en');
    expect(screen.getByText('Rule description is required. Add a description first.')).toBeTruthy();
    expect(screen.getByText('Generate RuleJSON')).toBeTruthy();
    expect(typeField.findControl()!.findSelect()!.findTrigger().getElement().textContent).toContain('String');
    expect(view.container.textContent).not.toContain('⟦');

    view.setLocale('fr-CA');
    await screen.findByText('⟦Rule description is required. Add a description first.⟧');
    expect(onUpdate).not.toHaveBeenCalled();
    expect(onUpdateClass).not.toHaveBeenCalled();
  });
});
