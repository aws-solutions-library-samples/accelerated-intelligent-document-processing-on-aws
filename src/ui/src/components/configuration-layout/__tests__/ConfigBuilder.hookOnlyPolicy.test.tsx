// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Configuration page applies a hook-only profile's rules from
 * constants/hook-only-policy.json, the file scripts/generate_hook_only_policy.py writes
 * from the library, and keeps no list of its own. Here the file gains entries no real
 * setting has (a hookable setting, a refused feature's setting with a feature key the
 * UI has no message for, and a rejected option): each one changes what the page
 * offers, with no change to the UI's code.
 */
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));
vi.mock('../../../constants/hook-only-policy.json', async (importOriginal) => {
  const real = ((await importOriginal()) as { default: Record<string, Record<string, unknown>> }).default;
  return {
    default: {
      ...real,
      hookableSettings: { ...real.hookableSettings, 'custom.model': { hookField: 'custom.model_lambda_hook_arn', step: 'Custom' } },
      uncoveredSettings: {
        ...real.uncoveredSettings,
        'custom.agent_model': { kind: 'refused_feature', reason: '', ref: 'future_feature' },
      },
      refusedFeatures: { ...real.refusedFeatures, future_feature: { name: 'a future feature', settings: [] } },
      rejectedOptions: {
        ...real.rejectedOptions,
        custom_mode: { setting: 'custom.mode', values: ['managed'], reason: 'calls its own models' },
      },
    },
  };
});

import ConfigBuilder from '../ConfigBuilder';

const SCHEMA = {
  type: 'object',
  properties: {
    model_routing: { type: 'object', properties: { require_lambda_hook: { type: 'boolean', title: 'Require the LambdaHook' } } },
    custom: {
      type: 'object',
      sectionLabel: 'Custom',
      properties: {
        model: { type: 'string', title: 'Custom model', enum: ['model-a', 'LambdaHook'] },
        agent_model: { type: 'string', title: 'Custom agent model', enum: ['model-a', 'model-b'] },
        mode: { type: 'string', title: 'Custom mode', enum: ['local', 'managed'] },
      },
    },
  },
};

const renderBuilder = (hookOnly: boolean) => {
  const { container } = render(
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder
          schema={SCHEMA}
          formValues={{
            model_routing: { require_lambda_hook: hookOnly },
            custom: { model: 'model-a', agent_model: 'model-a', mode: 'local' },
          }}
        />
      </MemoryRouter>
    </IntlProvider>,
  );
  const field = (label: string) =>
    createWrapper(container)
      .findAllFormFields()
      .find((f) => f.findLabel()?.getElement().textContent === label)!;
  const select = (label: string) => field(label).findControl()!.findSelect()!;
  const options = (label: string): string[] => {
    select(label).openDropdown();
    return select(label)
      .findDropdown()
      .findOptions()
      .map((o) => o.findLabel().getElement().textContent ?? '');
  };
  return { field, select, options };
};

describe('rules read from the generated policy file', () => {
  it('restrict a setting the file lists as hookable to LambdaHook', () => {
    expect(renderBuilder(true).options('Custom model')).toEqual(['LambdaHook']);
  });

  it('disable a setting of a feature the file refuses, with the generic reason for a feature the UI has no message for', () => {
    const page = renderBuilder(true);

    expect(page.select('Custom agent model').isDisabled()).toBe(true);
    expect(page.field('Custom agent model').findConstraint()!.getElement().textContent).toBe(
      'Not used in a hook-only profile: the feature this setting belongs to is turned off while a hook-only profile is active.',
    );
  });

  it('remove a value the file rejects, with the generic reason', () => {
    const page = renderBuilder(true);

    expect(page.options('Custom mode')).toEqual(['local']);
    expect(page.field('Custom mode').findConstraint()!.getElement().textContent).toContain(
      'Some choices are not offered in a hook-only profile',
    );
  });

  it('change nothing when the profile is not hook-only', () => {
    const page = renderBuilder(false);

    expect(page.options('Custom model')).toEqual(['model-a', 'LambdaHook']);
    expect(page.select('Custom agent model').isDisabled()).toBe(false);
    expect(page.options('Custom mode')).toEqual(['local', 'managed']);
  });
});
