// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The inspector's messages in English read as the literals they replaced: the ones that hold braces,
 * angle brackets, backslashes, apostrophes and line breaks (ICU escapes), the plural of the class
 * usage count, and the sentence built around the wrapper property name.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createIntl } from 'react-intl';
import en from '../../../i18n/en.json';
import { renderWithIntl as render } from '../../../test-utils/renderWithIntl';

vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

import SchemaInspector from '../SchemaInspector';
import ExamplesEditor from '../constraints/ExamplesEditor';
import PageTypesEditor from '../constraints/PageTypesEditor';
import StringConstraints from '../constraints/StringConstraints';
import { X_AWS_IDP_DOCUMENT_TYPE, X_AWS_IDP_VALIDATION_ENGINE } from '../../../constants/schemaConstants';

const documentClass = (overrides: Record<string, unknown> = {}) => ({
  id: 'class-1',
  name: 'Invoice',
  [X_AWS_IDP_DOCUMENT_TYPE]: true,
  attributes: { properties: {}, required: [] },
  ...overrides,
});

describe('SchemaInspector messages in English', () => {
  it('reads the document type class texts as before, escapes included', () => {
    render(<SchemaInspector selectedClass={documentClass()} onUpdate={vi.fn()} />);

    expect(screen.getByText('Class Inspector: Invoice')).toBeTruthy();
    expect(screen.getByText('Document types become top-level schemas. Shared classes are reusable definitions.')).toBeTruthy();
    expect(screen.getByText('This is a document type')).toBeTruthy();
    expect(
      screen.getByText(
        'Short category shown in the UI Sections panel as a "Skipped: <reason>" badge and in the evaluation markdown report. Common values: "instructions", "legal", "cover-page", "boilerplate". Only used when "Exclude from Processing" is checked.',
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        'Override the global extraction task prompt for this class. Leave blank to use the default. Supports the same placeholders as the global task prompt: {DOCUMENT_CLASS}, {ATTRIBUTE_NAMES_AND_DESCRIPTIONS}, {FEW_SHOT_EXAMPLES}, {DOCUMENT_TEXT}, {DOCUMENT_IMAGE}, and <<CACHEPOINT>>.',
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "When Schema Validation is enabled with Fail Action 'escalate', failing fields for this class are re-extracted with this stronger model. Overrides the global extraction.agentic.validation.escalation_model. Select empty to use the global default.",
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        'Pattern to match page text content. When matched during page-level classification, classifies the page as this type. Use case-insensitive patterns like (?i)(invoice\\s+number|amount\\s+due)',
      ),
    ).toBeTruthy();
    expect(screen.getByPlaceholderText('e.g., (?i)(invoice\\s+number|bill\\s+to)')).toBeTruthy();
    expect(screen.getByPlaceholderText('e.g., (?i).*(invoice|bill).*')).toBeTruthy();
  });

  it('reads the policy class texts as before', () => {
    render(<SchemaInspector selectedClass={documentClass()} onUpdate={vi.fn()} isRuleSchema />);

    expect(screen.getByText('Policy Class Properties')).toBeTruthy();
    expect(screen.getByText('Policy types become top-level schemas. Uncheck this for non-policy-type classes.')).toBeTruthy();
    expect(screen.getByText('This is a policy type')).toBeTruthy();
    expect(screen.getByPlaceholderText('e.g., (?i)(statement\\s+period)')).toBeTruthy();
  });

  it.each([
    [1, 'This class is referenced by 1 attribute'],
    [2, 'This class is referenced by 2 attributes'],
  ])('counts the attributes that reference the class: %i', (count, expected) => {
    const properties = Object.fromEntries(Array.from({ length: count }, (_, i) => [`address${i}`, { $ref: '#/$defs/Invoice' }]));
    const referrer = { id: 'class-2', name: 'Customer', attributes: { properties, required: [] } };
    render(<SchemaInspector selectedClass={documentClass()} availableClasses={[documentClass(), referrer]} onUpdate={vi.fn()} />);

    expect(screen.getByText(expected)).toBeTruthy();
  });

  it('reads the usage count at 0, 1 and 2', () => {
    const intl = createIntl({ locale: 'en' });
    const message = (en as Record<string, { defaultMessage: string }>)['schemaBuilder.inspector.usedInHelp'];
    const at = (count: number) => intl.formatMessage({ id: 'x', defaultMessage: message.defaultMessage }, { count });
    expect([0, 1, 2].map(at)).toEqual([
      'This class is referenced by 0 attributes',
      'This class is referenced by 1 attribute',
      'This class is referenced by 2 attributes',
    ]);
  });

  it('writes the resulting shape of a wrapped class as before', async () => {
    const wrapper = documentClass({
      'x-aws-idp-multi-instance': true,
      attributes: { properties: { items: { type: 'array', items: { type: 'object' } } }, required: [] },
    });
    render(<SchemaInspector selectedClass={wrapper} onUpdate={vi.fn()} />);

    expect(screen.getByText('instances[ ] → Invoice → { items }')).toBeTruthy();
    expect(
      screen.getByText(
        (_, element) =>
          element?.tagName === 'P' &&
          element.textContent ===
            "This class's top level is nothing but the array items, so it already looks like a packet of records — you would get instances[i].items[j], one level too many. Choose this class already lists them instead.",
      ),
    ).toBeTruthy();
  });

  it('shows the first four fields of a wrapped class and an ellipsis', () => {
    const properties = Object.fromEntries(['a', 'b', 'c', 'd', 'e'].map((name) => [name, { type: 'string' }]));
    render(
      <SchemaInspector
        selectedClass={documentClass({ 'x-aws-idp-multi-instance': true, attributes: { properties, required: [] } })}
        onUpdate={vi.fn()}
      />,
    );

    expect(screen.getByText('instances[ ] → Invoice → { a, b, c, d, … }')).toBeTruthy();
  });

  it('reads the attribute Array Item Type options as before', () => {
    render(
      <SchemaInspector
        selectedClass={documentClass()}
        selectedAttribute={{ type: 'array', items: { type: 'number' }, [X_AWS_IDP_VALIDATION_ENGINE]: 'llm' }}
        selectedAttributeName="amounts"
        availableClasses={[documentClass()]}
        onUpdate={vi.fn()}
      />,
    );

    expect(screen.getByText('Property Inspector: amounts')).toBeTruthy();
    expect(screen.getByText('Simple (number)')).toBeTruthy();
  });
});

describe('the few-shot examples editor and the string pattern in English', () => {
  it('reads the extraction prompt example, the notice and the count as before', () => {
    render(<ExamplesEditor examples={[{ id: 'e1', name: 'One' }]} onChange={vi.fn()} />);

    expect(screen.getByText('Few-Shot Examples (1)')).toBeTruthy();
    const placeholders = Array.from(document.querySelectorAll('textarea')).map((element) => element.getAttribute('placeholder'));
    expect(placeholders).toContain(
      'Expected attributes are:\n{\n  "invoiceNumber": "INV-2024-001",\n  "date": "2024-01-15",\n  "total": 1250.00\n}',
    );
    expect(screen.getByText('{FEW_SHOT_EXAMPLES}', { selector: 'code' })).toBeTruthy();
    expect(
      screen.getByPlaceholderText(
        "This is an example of the class 'Invoice'. Key characteristics: Has invoice number, date, line items, and total amount.",
      ),
    ).toBeTruthy();
  });

  it('shows the pattern example with its quantifier braces', () => {
    render(<StringConstraints attribute={{ type: 'string' }} onUpdate={vi.fn()} />);

    expect(screen.getByPlaceholderText('e.g., ^\\d{3}-\\d{2}-\\d{4}$ for SSN format')).toBeTruthy();
  });

  it('names a new example in English, and shows the position of an unnamed one', () => {
    const onChange = vi.fn();
    render(<ExamplesEditor examples={[{ id: 'e1' }, { id: 'e2' }]} onChange={onChange} />);

    expect(screen.getByText('Example 1')).toBeTruthy();
    expect(screen.getByText('Example 2')).toBeTruthy();
    screen.getByRole('button', { name: 'Add Example' }).click();
    expect(onChange.mock.calls[0][0][2].name).toBe('Example 3');
  });

  it('names a new page type with its English key', () => {
    const onChange = vi.fn();
    render(<PageTypesEditor pageTypes={[{ id: 'p1', name: 'First' }]} onChange={onChange} />);

    screen.getByRole('button', { name: 'Add Page Type' }).click();
    expect(onChange.mock.calls[0][0][1].name).toBe('PageType2');
  });
});
