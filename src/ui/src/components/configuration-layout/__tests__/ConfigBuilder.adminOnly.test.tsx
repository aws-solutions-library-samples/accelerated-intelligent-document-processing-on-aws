// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A setting the API marks `adminOnly` in the schema it serves is read-only for anyone
 * who is not an Admin, with a short reason, whatever its kind: a group of settings, a
 * list such as a step's post-step hooks, or a single field such as a LambdaHook
 * function ARN. An Admin edits them as usual, and unmarked settings stay editable.
 */
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

const role = { isAdmin: false, canWrite: true, loading: false };
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));
vi.mock('../../json-schema-builder/SchemaBuilder', () => ({ default: () => null }));

import ConfigBuilder from '../ConfigBuilder';
import frCA from '../../../i18n/fr-CA.json';

const schema = {
  type: 'object',
  properties: {
    hitl: {
      type: 'object',
      sectionLabel: 'Human review',
      adminOnly: true,
      properties: {
        confidence_threshold: { type: 'number', description: 'Threshold' },
        enabled: { type: 'boolean', description: 'Enabled' },
      },
    },
    summarization: {
      type: 'object',
      sectionLabel: 'Summarization',
      properties: {
        model: { type: 'string', description: 'Model' },
        model_lambda_hook_arn: { type: 'string', description: 'Hook ARN', adminOnly: true },
        hook_prompt: { type: 'string', description: 'Prompt', format: 'textarea', adminOnly: true },
        postHook: {
          type: 'array',
          description: 'Post-step hooks',
          adminOnly: true,
          items: { type: 'object', properties: { arn: { type: 'string', description: 'Hook' } } },
        },
      },
    },
  },
};

const formValues = {
  hitl: { confidence_threshold: 0.8, enabled: false },
  summarization: {
    model: 'some-model',
    model_lambda_hook_arn: 'arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-x',
    hook_prompt: 'a prompt',
    postHook: [{ arn: 'arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-post' }],
  },
};

const onChange = vi.fn();
const renderBuilder = (locale = 'en', translated: Record<string, string> = {}) =>
  render(
    <IntlProvider locale={locale} messages={translated}>
      <MemoryRouter>
        <ConfigBuilder schema={schema} formValues={formValues} onChange={onChange} />
      </MemoryRouter>
    </IntlProvider>,
  );

const inputWithValue = (container: HTMLElement, value: string | number): HTMLInputElement => {
  const input = Array.from(container.querySelectorAll('input')).find((el) => el.value === String(value));
  expect(input, `an input holding ${value}`).toBeDefined();
  return input as HTMLInputElement;
};

// Read-only, not disabled: the value stays focusable and read out.
const readOnly = (input: HTMLInputElement): boolean => input.readOnly && !input.matches(':disabled');
const editable = (input: HTMLInputElement): boolean => !input.readOnly && !input.matches(':disabled');

describe('Admin-only settings in the configuration editor', () => {
  beforeEach(() => {
    Object.assign(role, { isAdmin: false, canWrite: true, loading: false });
    onChange.mockClear();
  });

  it('are read-only for an Author, with a reason, and other settings stay editable', () => {
    const { container } = renderBuilder();

    expect(readOnly(inputWithValue(container, 0.8))).toBe(true);
    expect(readOnly(inputWithValue(container, formValues.summarization.model_lambda_hook_arn))).toBe(true);
    expect(editable(inputWithValue(container, 'some-model'))).toBe(true);
    expect(container.textContent).toContain('Only Admins can change these settings');
    expect(container.textContent).toContain('Only Admins can change this setting');
    expect(container.textContent).not.toContain('review queue settings');
  });

  it('keep a read-only list expandable, and its items read-only', () => {
    const { container } = renderBuilder();
    const expand = container.querySelector<HTMLButtonElement>('[data-admin-only] button[aria-label="Expand list"]');
    expect(expand, 'the list expand button').not.toBeNull();
    expect(expand!.disabled).toBe(false);

    fireEvent.click(expand!);

    expect(readOnly(inputWithValue(container, formValues.summarization.postHook[0].arn))).toBe(true);
  });

  it('keep a read-only prompt read-only in the expanded editor', () => {
    const { getByText } = renderBuilder();

    fireEvent.click(getByText('Expand editor'));

    const modalTextareas = Array.from(document.querySelectorAll<HTMLTextAreaElement>('textarea')).filter((el) => el.rows === 28);
    expect(modalTextareas).toHaveLength(1);
    expect(modalTextareas[0].readOnly).toBe(true);
  });

  it('ignore a click on a read-only toggle', () => {
    const { container } = renderBuilder();
    const toggle = container.querySelector<HTMLInputElement>('[data-admin-only] input[type="checkbox"]');
    expect(toggle, 'the hitl enabled toggle').not.toBeNull();

    fireEvent.click(toggle!);

    expect(onChange).not.toHaveBeenCalled();
  });

  it('are not shown read-only while the role is still loading', () => {
    Object.assign(role, { isAdmin: false, loading: true });
    const { container } = renderBuilder();

    expect(container.querySelector('[data-admin-only]')).toBeNull();
  });

  it('are editable for an Admin, with no notice', () => {
    Object.assign(role, { isAdmin: true });
    const { container } = renderBuilder();

    expect(editable(inputWithValue(container, 0.8))).toBe(true);
    expect(editable(inputWithValue(container, formValues.summarization.model_lambda_hook_arn))).toBe(true);
    expect(container.querySelector('[data-admin-only]')).toBeNull();
  });

  it('give their reason in French (Canada)', () => {
    const catalog = frCA as Record<string, { message: string }>;
    const french = Object.fromEntries(Object.entries(catalog).map(([id, entry]) => [id, entry.message]));
    const { container } = renderBuilder('fr-CA', french);

    for (const id of ['configuration.builder.adminOnlySection', 'configuration.builder.adminOnlyField']) {
      expect(catalog[id]?.message, `a fr-CA translation of ${id}`).toBeTruthy();
      expect(container.textContent).toContain(catalog[id].message);
    }
  });
});
