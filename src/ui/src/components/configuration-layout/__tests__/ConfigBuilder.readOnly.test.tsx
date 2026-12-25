// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The form of a profile that cannot be saved shows its settings read-only.
 *
 * `default` and the stack-managed profiles cannot be saved in the editor. Their toggles
 * and fields still responded to a click and to typing, and only the banner and a greyed
 * Save changes said the change could not be kept, so the page read as editable (#3062).
 * With `readOnly` every input of the Processing Settings tab is read-only, a change goes
 * nowhere, and the list buttons and Restore default are not offered.
 */

import React from 'react';
import { describe, it, expect, vi } from 'vitest';
import { fireEvent, render as rtlRender, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));

import ConfigBuilder from '../ConfigBuilder';

// ConfigBuilder formats its text with react-intl, so it renders under an English provider.
const render = (ui: React.ReactElement) =>
  rtlRender(
    <IntlProvider locale="en" defaultLocale="en">
      {ui}
    </IntlProvider>,
  );

const SCHEMA = {
  type: 'object',
  properties: {
    extraction: {
      type: 'object',
      sectionLabel: 'Extraction',
      properties: {
        enabled_flag: { type: 'boolean', default: true },
        max_retries: { type: 'number', minimum: 0, maximum: 5 },
        task_prompt: { type: 'string' },
        mode: { type: 'string', enum: ['simple', 'advanced'] },
      },
    },
  },
};
const VALUES = { extraction: { enabled_flag: true, max_retries: 2, task_prompt: 'Extract', mode: 'simple' } };
const DEFAULTS = { extraction: { enabled_flag: false, max_retries: 3, task_prompt: 'Other', mode: 'advanced' } };

const renderBuilder = (readOnly: boolean) => {
  const onChange = vi.fn();
  render(
    <MemoryRouter>
      <ConfigBuilder schema={SCHEMA} formValues={VALUES} defaultConfig={DEFAULTS} onChange={onChange} readOnly={readOnly} />
    </MemoryRouter>,
  );
  const field = (label: string): HTMLElement => {
    const found = screen.getByText(label).closest('.compact-form-field');
    if (!found) throw new Error(`no field rendered for ${label}`);
    return found as HTMLElement;
  };
  return { onChange, field };
};

describe('ConfigBuilder readOnly', () => {
  it('makes every kind of input read-only, and a change goes nowhere', () => {
    const { onChange, field } = renderBuilder(true);

    const toggle = field('Enabled Flag').querySelector('input[type="checkbox"]') as HTMLInputElement;
    const number = field('Max Retries').querySelector('input[type="number"]') as HTMLInputElement;
    const prompt = field('Task Prompt').querySelector('textarea') as HTMLTextAreaElement;
    expect(toggle).toHaveAttribute('aria-disabled', 'true');
    expect(number).toHaveAttribute('readonly');
    expect(prompt).toHaveAttribute('readonly');
    expect(field('Mode').querySelector('button[aria-disabled="true"]')).toBeTruthy();

    fireEvent.click(toggle);
    fireEvent.change(number, { target: { value: '4' } });
    fireEvent.change(prompt, { target: { value: 'Changed' } });
    expect(onChange).not.toHaveBeenCalled();
  });

  it('does not offer Restore default', () => {
    renderBuilder(true);
    expect(screen.queryByText('Restore default')).toBeNull();
  });

  it('leaves an editable profile editable', () => {
    const { onChange, field } = renderBuilder(false);

    const toggle = field('Enabled Flag').querySelector('input[type="checkbox"]') as HTMLInputElement;
    expect(toggle).not.toHaveAttribute('aria-disabled', 'true');
    expect(screen.getAllByText('Restore default').length).toBeGreaterThan(0);
    fireEvent.click(toggle);
    expect(onChange).toHaveBeenCalled();
  });
});

// The Document Schema and Policy Schema editors follow the same prop, so a profile that
// cannot be saved offers no control there that would change its classes.
describe('ConfigBuilder readOnly schema editors', () => {
  const CLASSES = [
    {
      id: 'class-invoice',
      name: 'Invoice',
      'x-aws-idp-document-type': true,
      attributes: { type: 'object', properties: { InvoiceNumber: { type: 'string' } }, required: [] },
    },
  ];

  const renderTab = (tab: 'extraction-schema' | 'rule-schema', readOnly: boolean) =>
    render(
      <MemoryRouter>
        <ConfigBuilder
          schema={SCHEMA}
          formValues={VALUES}
          defaultConfig={DEFAULTS}
          onChange={vi.fn()}
          readOnly={readOnly}
          activeTabId={tab}
          onTabChange={vi.fn()}
          extractionSchema={CLASSES}
          ruleSchema={CLASSES}
          showRuleSchema
          onSchemaChange={vi.fn()}
          onRuleSchemaChange={vi.fn()}
        />
      </MemoryRouter>,
    );

  it('makes the Document Schema editor read-only', () => {
    renderTab('extraction-schema', true);
    expect(screen.getByText('Schema Builder')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add Class' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Wipe All' })).toBeNull();
  });

  it('makes the Policy Schema editor read-only', () => {
    renderTab('rule-schema', true);
    expect(screen.getByText('Schema Builder')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add Policy Class' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Wipe All' })).toBeNull();
  });

  it('leaves the schema editors of an editable profile editable', () => {
    renderTab('extraction-schema', false);
    expect(screen.getAllByRole('button', { name: 'Add Class' }).length).toBeGreaterThan(0);
  });
});
