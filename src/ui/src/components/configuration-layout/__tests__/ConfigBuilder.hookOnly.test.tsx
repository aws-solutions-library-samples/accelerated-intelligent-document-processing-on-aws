// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A hook-only profile (`model_routing.require_lambda_hook`) on the Configuration page.
 *
 * With the setting on, a model setting that can use the hook offers only LambdaHook
 * and flags a value that names another model; a setting of a feature turned off while
 * a hook-only profile is active is disabled with the reason; an option with no hook
 * path is not offered; a setting the policy leaves alone (an external model behind its
 * own endpoint) is unchanged. With the setting off every field is as it was: the full
 * option list, enabled, with no notes.
 *
 * Which settings get which treatment comes from constants/hook-only-policy.json; the
 * file ConfigBuilder.hookOnlyPolicy.test.tsx shows a change to that file reaching the page.
 */
import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render } from '@testing-library/react';
import createWrapper, { type FormFieldWrapper } from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));

import ConfigBuilder from '../ConfigBuilder';

const MODELS = ['us.amazon.nova-pro-v1:0', 'LambdaHook', 'us.anthropic.claude-sonnet-5'];

const SCHEMA = {
  type: 'object',
  properties: {
    model_routing: {
      type: 'object',
      sectionLabel: 'Model routing',
      properties: { require_lambda_hook: { type: 'boolean', title: 'Require the LambdaHook', default: false } },
    },
    use_aws_blueprints: { type: 'boolean', title: 'Blueprint mode', default: false },
    ocr: {
      type: 'object',
      sectionLabel: 'OCR',
      properties: { backend: { type: 'string', title: 'OCR backend', enum: ['textract', 'bedrock', 'bda', 'none'] } },
    },
    extraction: {
      type: 'object',
      sectionLabel: 'Extraction',
      properties: {
        model: { type: 'string', title: 'Extraction model', enum: MODELS },
        confidence: {
          type: 'object',
          properties: {
            decision_model: { type: 'string', title: 'Decision model', enum: ['', 'arn:endpoint-a'] },
            escalation_model: { type: 'string', title: 'Escalation model', enum: ['', ...MODELS] },
          },
        },
      },
    },
    classification: {
      type: 'object',
      sectionLabel: 'Classification',
      properties: {
        split_then_classify: {
          type: 'object',
          properties: {
            section_classification: {
              type: 'object',
              properties: { embeddings: { type: 'object', properties: { model: { type: 'string', title: 'Embeddings model' } } } },
            },
          },
        },
      },
    },
    agents: {
      type: 'object',
      sectionLabel: 'Agents',
      properties: {
        chat_companion: { type: 'object', properties: { model_id: { type: 'string', title: 'Chat companion model', enum: MODELS } } },
      },
    },
  },
};

const values = (hookOnly: boolean, overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
  model_routing: { require_lambda_hook: hookOnly },
  use_aws_blueprints: false,
  ocr: { backend: 'textract' },
  extraction: { model: 'us.amazon.nova-pro-v1:0', confidence: { decision_model: '' } },
  classification: { split_then_classify: { section_classification: { embeddings: { model: '' } } } },
  agents: { chat_companion: { model_id: 'us.anthropic.claude-sonnet-5' } },
  ...overrides,
});

const renderBuilder = (formValues: Record<string, unknown>) => {
  const { container } = render(
    <IntlProvider locale="en">
      <MemoryRouter>
        <ConfigBuilder schema={SCHEMA} formValues={formValues} />
      </MemoryRouter>
    </IntlProvider>,
  );
  const field = (label: string): FormFieldWrapper => {
    const found = createWrapper(container)
      .findAllFormFields()
      .find((f) => f.findLabel()?.getElement().textContent === label);
    if (!found) throw new Error(`no field labelled ${label}`);
    return found;
  };
  const options = (label: string): string[] => {
    const select = field(label).findControl()!.findSelect()!;
    select.openDropdown();
    return select
      .findDropdown()
      .findOptions()
      .map((o) => o.findLabel().getElement().textContent ?? '');
  };
  const text = (label: string, part: 'constraint' | 'warning'): string | null =>
    (part === 'constraint' ? field(label).findConstraint() : field(label).findWarning())?.getElement().textContent ?? null;
  return { field, options, text };
};

describe('a model setting the hook can serve', () => {
  it('offers only LambdaHook in a hook-only profile, and flags a value naming another model', () => {
    const page = renderBuilder(values(true));

    expect(page.options('Extraction model')).toEqual(['LambdaHook']);
    expect(page.text('Extraction model', 'constraint')).toContain('LambdaHook is the only model offered');
    expect(page.text('Extraction model', 'warning')).toBe(
      'us.amazon.nova-pro-v1:0 is not allowed in a hook-only profile, and a save is refused: choose LambdaHook.',
    );
  });

  it('flags nothing once it names LambdaHook', () => {
    const page = renderBuilder(values(true, { extraction: { model: 'LambdaHook', confidence: { decision_model: '' } } }));

    expect(page.text('Extraction model', 'warning')).toBeNull();
  });

  it('offers the full list, with no notes, when the profile is not hook-only', () => {
    const page = renderBuilder(values(false));

    expect(page.options('Extraction model')).toEqual(MODELS);
    expect(page.text('Extraction model', 'constraint')).toBeNull();
    expect(page.text('Extraction model', 'warning')).toBeNull();
  });

  it('says what to enter in a free-text model setting', () => {
    expect(renderBuilder(values(true)).text('Embeddings model', 'constraint')).toBe(
      'Hook-only profile: enter LambdaHook and set its hook ARN.',
    );
    expect(renderBuilder(values(false)).text('Embeddings model', 'constraint')).toBeNull();
  });
});

describe('an escalation model, which may be left empty', () => {
  it('keeps the empty choice beside LambdaHook in a hook-only profile, with no warning for it', () => {
    const page = renderBuilder(
      values(true, {
        extraction: { model: 'LambdaHook', confidence: { decision_model: '', escalation_model: '' } },
      }),
    );

    // The empty choice's label is the enum's own label for '' (blank here).
    expect(page.options('Escalation model')).toEqual(['', 'LambdaHook']);
    expect(page.options('Extraction model')).toEqual(['LambdaHook']);
    expect(page.text('Escalation model', 'warning')).toBeNull();
    expect(page.text('Escalation model', 'constraint')).toBe(
      'Hook-only profile: choose LambdaHook, or leave it empty so that no other model is named.',
    );
    expect(page.text('Extraction model', 'constraint')).toContain('LambdaHook is the only model offered');
  });

  it('still flags an escalation model that names a Bedrock model', () => {
    const page = renderBuilder(
      values(true, {
        extraction: { model: 'LambdaHook', confidence: { decision_model: '', escalation_model: 'us.anthropic.claude-sonnet-5' } },
      }),
    );

    expect(page.text('Escalation model', 'warning')).toContain('us.anthropic.claude-sonnet-5 is not allowed');
  });
});

describe('a rejected option stored in another case', () => {
  it('is flagged as the server refuses it', () => {
    const page = renderBuilder(values(true, { ocr: { backend: 'BDA' } }));

    expect(page.text('OCR backend', 'warning')).toContain('Bedrock Data Automation is not offered in a hook-only profile');
  });
});

describe('a setting of a feature turned off while a hook-only profile is active', () => {
  it('is disabled with the reason', () => {
    const page = renderBuilder(values(true));

    expect(page.field('Chat companion model').findControl()!.findSelect()!.isDisabled()).toBe(true);
    expect(page.text('Chat companion model', 'constraint')).toBe(
      'Not used in a hook-only profile: the agent chat is turned off while a hook-only profile is active.',
    );
  });

  it('is enabled, with its full list, when the profile is not hook-only', () => {
    const page = renderBuilder(values(false));

    expect(page.field('Chat companion model').findControl()!.findSelect()!.isDisabled()).toBe(false);
    expect(page.options('Chat companion model')).toEqual(MODELS);
    expect(page.text('Chat companion model', 'constraint')).toBeNull();
  });
});

describe('a setting the policy leaves alone', () => {
  it('is unchanged in a hook-only profile (an external model behind its own endpoint)', () => {
    const page = renderBuilder(values(true));

    expect(page.field('Decision model').findControl()!.findSelect()!.isDisabled()).toBe(false);
    expect(page.options('Decision model')).toEqual(['', 'arn:endpoint-a']);
    expect(page.text('Decision model', 'constraint')).toBeNull();
  });
});

describe('an option with no hook path', () => {
  it('is not offered by the OCR backend picker in a hook-only profile, with the reason', () => {
    const page = renderBuilder(values(true));

    expect(page.options('OCR backend')).toEqual(['textract', 'bedrock', 'none']);
    expect(page.text('OCR backend', 'constraint')).toContain('Bedrock Data Automation is not offered in a hook-only profile');
  });

  it('is offered when the profile is not hook-only', () => {
    const page = renderBuilder(values(false));

    expect(page.options('OCR backend')).toEqual(['textract', 'bedrock', 'bda', 'none']);
    expect(page.text('OCR backend', 'constraint')).toBeNull();
  });

  it('flags a selected value a save is refused for', () => {
    const page = renderBuilder(values(true, { ocr: { backend: 'bda' } }));

    expect(page.text('OCR backend', 'warning')).toContain('Bedrock Data Automation is not offered in a hook-only profile');
  });

  it('keeps Blueprint mode from being turned on, and lets a profile that has it on turn it off', () => {
    const off = renderBuilder(values(true));
    expect(off.field('Blueprint mode').findControl()!.findToggle()!.findNativeInput().getElement()).toBeDisabled();
    expect(off.text('Blueprint mode', 'constraint')).toContain('Blueprint mode cannot be on in a hook-only profile');

    const on = renderBuilder(values(true, { use_aws_blueprints: true }));
    expect(on.field('Blueprint mode').findControl()!.findToggle()!.findNativeInput().getElement()).not.toBeDisabled();
    expect(on.text('Blueprint mode', 'warning')).toContain('Blueprint mode cannot be on in a hook-only profile');
  });

  it('leaves Blueprint mode alone when the profile is not hook-only', () => {
    const page = renderBuilder(values(false));

    expect(page.field('Blueprint mode').findControl()!.findToggle()!.findNativeInput().getElement()).not.toBeDisabled();
    expect(page.text('Blueprint mode', 'constraint')).toBeNull();
  });
});

describe('the setting itself', () => {
  it('reads a stored string as the backend does', () => {
    expect(renderBuilder(values(false, { model_routing: { require_lambda_hook: 'true' } })).options('Extraction model')).toEqual([
      'LambdaHook',
    ]);
    expect(renderBuilder(values(false, { model_routing: { require_lambda_hook: 'false' } })).options('Extraction model')).toEqual(MODELS);
  });
});
