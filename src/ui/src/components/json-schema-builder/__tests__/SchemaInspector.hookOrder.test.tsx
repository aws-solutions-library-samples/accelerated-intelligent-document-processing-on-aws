// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The inspector shows a class's settings when no attribute is selected and the
 * attribute's settings when one is, and it calls the same hooks in the same order in
 * both views. When the attribute view's hooks sat after the class view's early return,
 * moving the selection between a class and one of its attributes changed how many hooks
 * ran. React 18 reports that in development ("React has detected a change in the order
 * of Hooks") rather than throwing, and carries on with whatever state it has, so these
 * tests fail on that report as well as on what the view shows.
 *
 * React 18 reports it for a move from the class view to an attribute, which the first
 * case makes, and only once per component in a test file, so that case is the one that
 * goes red against the misplaced hooks. The other cases are regression guards for the
 * remaining directions, which React 18 does not report.
 */
import React from 'react';
import { render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ canWrite: true, canDeleteConfig: false }) }));

import SchemaInspector from '../SchemaInspector';

type InspectorProps = React.ComponentProps<typeof SchemaInspector>;
type SchemaClass = NonNullable<InspectorProps['selectedClass']>;
type SchemaAttribute = NonNullable<InspectorProps['selectedAttribute']>;

const ATTRIBUTE = { type: 'string', description: 'The invoice number' } as unknown as SchemaAttribute;

const INVOICE = {
  id: 'c1',
  name: 'Invoice',
  'x-aws-idp-document-type': true,
  attributes: { properties: { invoice_number: ATTRIBUTE }, required: [] },
} as unknown as SchemaClass;

type Selection = { attribute: SchemaAttribute | null; name: string | null };

const CLASS_VIEW: Selection = { attribute: null, name: null };
const ATTRIBUTE_VIEW: Selection = { attribute: ATTRIBUTE, name: 'invoice_number' };

const inspector = ({ attribute, name }: Selection) => (
  <IntlProvider locale="en">
    <SchemaInspector selectedClass={INVOICE} selectedAttribute={attribute} selectedAttributeName={name} onUpdate={vi.fn()} />
  </IntlProvider>
);

const heading = (container: HTMLElement): string => createWrapper(container).findHeader()?.findHeadingText().getElement().textContent ?? '';

// What React writes to console.error when a component's hooks change between renders.
const HOOK_ORDER_REPORT = /order of Hooks|Rules of Hooks|Rendered (more|fewer) hooks|Expected static flag was missing/;

describe('moving the selection between a class and its attribute', () => {
  let consoleError: MockInstance<typeof console.error>;
  beforeEach(() => {
    consoleError = vi.spyOn(console, 'error');
  });
  afterEach(() => {
    const reports = consoleError.mock.calls.map((args) => args.map(String).join(' ')).filter((text) => HOOK_ORDER_REPORT.test(text));
    consoleError.mockRestore();
    expect(reports).toEqual([]);
  });

  it.each([
    ['class to attribute', CLASS_VIEW, ATTRIBUTE_VIEW, 'Property Inspector: invoice_number'],
    ['attribute to class', ATTRIBUTE_VIEW, CLASS_VIEW, 'Class Inspector: Invoice'],
  ])('renders the new view from %s', (_label, from, to, expected) => {
    const { container, rerender } = render(inspector(from));

    rerender(inspector(to));

    expect(heading(container)).toBe(expected);
  });

  it('shows the attribute name to rename after going to the class view and back', () => {
    const { container, rerender } = render(inspector(ATTRIBUTE_VIEW));

    rerender(inspector(CLASS_VIEW));
    rerender(inspector(ATTRIBUTE_VIEW));

    const nameField = createWrapper(container)
      .findAllFormFields()
      .find((f) => f.findLabel()?.getElement().textContent === 'Attribute Name')!;
    expect(nameField.findControl()!.findInput()!.getInputValue()).toBe('invoice_number');
  });
});
