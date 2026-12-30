// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The outcome of a routing rule in its dialog, by the stage of its table: the outcomes
 * offered, running the document again from a step (start step, profile, overrides),
 * overriding settings at a hook point, what is refused before the rule is kept, and the
 * hook result input of a hook point.
 */

import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import createWrapper, { type FormFieldWrapper } from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { HookOnlyProfileContext } from '../../../contexts/hook-only-profile';
import RoutingRuleModal from '../RoutingRuleModal';
import type { RoutingRule } from '../routing-types';

const RULE: RoutingRule = {
  id: 'poor-read',
  label: 'Poor read',
  enabled: true,
  conditions: [{ input: 'page_count', path: '', aggregate: 'any', test: '> 0' }],
  actions: [],
  reason: '',
};

type ModalProps = React.ComponentProps<typeof RoutingRuleModal>;

const renderModal = (props: Partial<ModalProps> = {}) => {
  const onSave = vi.fn();
  render(
    <IntlProvider locale="en">
      <RoutingRuleModal
        visible
        rule={RULE}
        otherIds={[]}
        queues={[{ id: 'default', name: 'Default' }]}
        classes={[]}
        policyClasses={[]}
        profiles={['claims', 'plain-text']}
        currentProfile="claims"
        onSave={onSave}
        onDismiss={vi.fn()}
        {...props}
      />
    </IntlProvider>,
  );
  return onSave;
};

const modal = () => createWrapper(document.body).findModal()!;
const save = (): void => {
  fireEvent.click(screen.getByRole('button', { name: 'Save routing rule' }));
};
const saved = (onSave: ReturnType<typeof vi.fn>): RoutingRule => onSave.mock.calls.at(-1)![0] as RoutingRule;
const radios = (): string[] => screen.getAllByRole('radio').map((radio) => (radio as HTMLInputElement).value);
const field = (label: string): FormFieldWrapper =>
  modal()
    .findContent()
    .findAllFormFields()
    .find((candidate) => candidate.findLabel()?.getElement().textContent === label)!;
const choose = (label: string, value: string): void => {
  const select = field(label).findControl()!.findSelect()!;
  act(() => select.openDropdown());
  act(() => select.selectOptionByValue(value));
};
const optionValues = (label: string): string[] => {
  const select = field(label).findControl()!.findSelect()!;
  act(() => select.openDropdown());
  const values = select
    .findDropdown()
    .findOptions()
    .map((option) => option.getElement().getAttribute('data-value') ?? '');
  act(() => select.closeDropdown());
  return values;
};
const overrides = () => field('Settings to override').findControl()!.findAttributeEditor()!;
const addOverride = (key: string, value: string): void => {
  act(() => overrides().findAddButton().click());
  const row = overrides().findRows().at(-1)!;
  const select = row.findField(1)!.findControl()!.findSelect()!;
  act(() => select.openDropdown());
  act(() => select.selectOptionByValue(key));
  const input = row.findField(2)!.findControl()!.findInput();
  if (input) act(() => input.setInputValue(value));
  else {
    const toggle = row.findField(2)!.findControl()!.findSelect()!;
    act(() => toggle.openDropdown());
    act(() => toggle.selectOptionByValue(value));
  }
};

describe('the outcomes of a routing rule', () => {
  it('are a queue, no review or a new run at the Review Routing step', () => {
    renderModal();

    expect(radios()).toEqual(['queue', 'no_review', 'run_from']);
  });

  it('are no action, a new run or an override in a table that runs after a step', () => {
    renderModal({ stage: 'post_ocr' });

    expect(radios()).toEqual(['no_review', 'run_from', 'override']);
    expect(screen.getByRole('radio', { name: /No action/ })).toBeTruthy();
  });

  it('start a new rule with no action at a hook point, and with the Default queue at the Review Routing step', () => {
    const atHook = renderModal({ stage: 'post_ocr', rule: null });
    expect((screen.getByRole('radio', { name: /No action/ }) as HTMLInputElement).checked).toBe(true);
    act(() => {
      fireEvent.change(modal().findContent().findAll('input')[0].getElement(), { target: { value: 'new-rule' } });
    });
    save();
    expect(saved(atHook).actions).toEqual([]);
  });

  it('keep a queue outcome a hook-point table holds, and say it does not apply there', () => {
    const onSave = renderModal({ stage: 'post_classification', rule: { ...RULE, actions: [{ type: 'review_queue', queue: 'default' }] } });

    expect(radios()).toEqual(['no_review', 'run_from', 'override', 'queue']);
    save();
    expect(screen.getByText(/A table that runs here cannot take this outcome/)).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe('a table after extraction', () => {
  it('offers no action, a new run from policy rule validation or earlier, or an override', () => {
    renderModal({ stage: 'post_extraction' });

    expect(radios()).toEqual(['no_review', 'run_from', 'override']);
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));
    expect(optionValues('Start at')).toEqual(['classification', 'extraction', 'assessment', 'policy_rule_validation']);
  });

  it('tests the inputs that have a value after extraction, and hook results', () => {
    renderModal({ stage: 'post_extraction', rule: { ...RULE, conditions: [{ input: '', path: '', aggregate: 'any', test: '' }] } });

    expect(optionValues('Input')).toEqual([
      'document_class',
      'section_classes',
      'class_present',
      'page_count',
      'section_count',
      'confidence_alert_count',
      'missing_required_field_count',
      'extraction_failed_count',
      'route_missing_required_fields',
      'field_value',
      'reviewed',
      'processing_mode',
      'hook_result',
    ]);
  });
});

describe('an input a table reads before it has a value', () => {
  it('is kept, and refused as the server refuses it', () => {
    const onSave = renderModal({
      stage: 'post_ocr',
      rule: { ...RULE, conditions: [{ input: 'field_value', path: 'Invoice.Total', aggregate: 'any', test: '> 0' }] },
    });

    expect(optionValues('Input')).toContain('field_value');
    save();
    expect(screen.getByText(/This input has no value where the table runs/)).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe('running the document again in Blueprint mode', () => {
  it('starts at policy rule validation only, and refuses another step a rule holds', () => {
    const onSave = renderModal({
      stage: 'post_rule_validation',
      blueprintMode: true,
      rule: { ...RULE, actions: [{ type: 'run_from', start_at: 'extraction', profile: 'plain-text' }] },
    });

    expect(optionValues('Start at')).toEqual(['policy_rule_validation', 'extraction']);
    save();
    expect(screen.getByText(/which runs a document again from policy rule validation only/)).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();

    choose('Start at', 'policy_rule_validation');
    save();
    expect(saved(onSave).actions).toEqual([{ type: 'run_from', start_at: 'policy_rule_validation', profile: 'plain-text' }]);
  });
});

describe('running the document again from a step', () => {
  it('is stored with its start step and profile', () => {
    const onSave = renderModal({ stage: 'post_rule_validation' });
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));

    expect(optionValues('Start at')).toEqual(['classification', 'extraction', 'assessment', 'policy_rule_validation']);
    // The profile being edited is offered as This profile, not by its name.
    expect(optionValues('Profile')).toEqual(['', 'plain-text']);
    choose('Start at', 'classification');
    choose('Profile', 'plain-text');
    save();

    expect(saved(onSave).actions).toEqual([{ type: 'run_from', start_at: 'classification', profile: 'plain-text' }]);
    expect(saved(onSave).reason).toBe('');
  });

  it('offers the other profiles by name, whatever order the profile list arrives in', () => {
    renderModal({ stage: 'post_rule_validation', profiles: ['routing-demo', 'claims', 'Escalate-demo', 'plain-text', 'default'] });
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));

    expect(optionValues('Profile')).toEqual(['', 'default', 'Escalate-demo', 'plain-text', 'routing-demo']);
  });

  it('starts at the step after the stage, or an earlier one', () => {
    renderModal({ stage: 'post_ocr' });
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));

    expect(optionValues('Start at')).toEqual(['classification']);
  });

  it('needs a start step, and another profile or a setting', () => {
    const onSave = renderModal();
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));
    save();

    expect(screen.getByText('Choose the step the document runs again from.')).toBeTruthy();
    expect(screen.getByText('Choose another profile, or add a setting to override.')).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('is stored with the overrides of the steps it runs, typed', () => {
    const onSave = renderModal();
    fireEvent.click(screen.getByRole('radio', { name: /Run again from a step/ }));
    choose('Start at', 'extraction');
    addOverride('extraction.model', 'us.anthropic.claude-sonnet');
    addOverride('extraction.temperature', '0.2');
    save();

    expect(saved(onSave).actions).toEqual([
      {
        type: 'run_from',
        start_at: 'extraction',
        overrides: { 'extraction.model': 'us.anthropic.claude-sonnet', 'extraction.temperature': 0.2 },
      },
    ]);
  });
});

describe('overriding settings at a hook point', () => {
  // An override changes the settings of the steps that run after the table's stage, in
  // this run. The server carries it out at a hook point and refuses it at the Review
  // Routing step, which does not offer it.
  const overrideRule = (settings: Record<string, unknown>): RoutingRule => ({
    ...RULE,
    actions: [{ type: 'override', overrides: settings }],
  });

  it('can be chosen, with its help text', () => {
    renderModal({ stage: 'post_ocr' });

    expect((screen.getByRole('radio', { name: /Override settings/ }) as HTMLInputElement).disabled).toBe(false);
    expect(screen.queryByText('Not supported yet.')).toBeNull();
  });

  it('is stored with the settings of the steps after the stage, typed', () => {
    const onSave = renderModal({ stage: 'post_classification' });
    fireEvent.click(screen.getByRole('radio', { name: /Override settings/ }));
    save();
    expect(screen.getByText('Add a setting to override.')).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();

    act(() => overrides().findAddButton().click());
    const select = overrides().findRow(1)!.findField(1)!.findControl()!.findSelect()!;
    act(() => select.openDropdown());
    const offered = select
      .findDropdown()
      .findOptions()
      .map((option) => option.getElement().getAttribute('data-value'));
    expect(offered.some((key) => key?.startsWith('classification.'))).toBe(false);
    expect(offered).toContain('extraction.model');
    act(() => select.selectOptionByValue('extraction.model'));
    act(() => overrides().findRow(1)!.findField(2)!.findControl()!.findInput()!.setInputValue('us.anthropic.claude-sonnet'));
    save();

    expect(saved(onSave).actions).toEqual([{ type: 'override', overrides: { 'extraction.model': 'us.anthropic.claude-sonnet' } }]);
  });

  it('offers the settings of summarization alone after policy rule validation', () => {
    const onSave = renderModal({ stage: 'post_rule_validation', rule: overrideRule({ 'summarization.enabled': false }) });
    act(() => overrides().findAddButton().click());
    const select = overrides().findRow(2)!.findField(1)!.findControl()!.findSelect()!;
    act(() => select.openDropdown());
    const offered = select
      .findDropdown()
      .findOptions()
      .map((option) => option.getElement().getAttribute('data-value'));
    act(() => select.closeDropdown());
    expect(offered.every((key) => key?.startsWith('summarization.'))).toBe(true);
    act(() => overrides().findRow(2)!.findRemoveButton()!.click());

    save();
    expect(saved(onSave).actions).toEqual([{ type: 'override', overrides: { 'summarization.enabled': false } }]);
  });

  it('refuses a setting of a step that has run', () => {
    const onSave = renderModal({ stage: 'post_extraction', rule: overrideRule({ 'extraction.model': 'm' }) });

    save();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('checks the settings a held one names', () => {
    const onSave = renderModal({ stage: 'post_ocr', rule: overrideRule({ 'extraction.temperature': 3 }) });

    save();
    expect(screen.getByText('Enter a number from 0 to 1.')).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
  });
});

describe('the result of an earlier hook', () => {
  const HOOK_RULE: RoutingRule = {
    ...RULE,
    conditions: [{ input: 'hook_result', path: 'ocr-scorer', aggregate: 'any', test: '"LOW"' }],
  };

  it('is an input of a hook-point table, read by feature id and key', () => {
    const onSave = renderModal({ stage: 'post_ocr', rule: HOOK_RULE });

    expect(screen.getByText('Feature id and key')).toBeTruthy();
    save();
    expect(screen.getByText('Enter the feature id of the hook, a dot, then the key of its result.')).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();

    const path = field('Feature id and key').findControl()!.findInput()!;
    act(() => path.setInputValue('ocr-scorer.ocr_quality'));
    save();
    expect(saved(onSave).conditions[0]).toEqual({ input: 'hook_result', path: 'ocr-scorer.ocr_quality', aggregate: 'any', test: '"LOW"' });
  });

  it('is refused at the Review Routing step, where it has no value', () => {
    const onSave = renderModal({ rule: { ...HOOK_RULE, conditions: [{ ...HOOK_RULE.conditions[0], path: 'ocr-scorer.ocr_quality' }] } });

    save();
    expect(screen.getByText(/This input has no value where the table runs/)).toBeTruthy();
    expect(onSave).not.toHaveBeenCalled();
  });

  it('is not offered at the Review Routing step', () => {
    renderModal({ rule: { ...RULE, conditions: [{ input: '', path: '', aggregate: 'any', test: '' }] } });
    const select = field('Input').findControl()!.findSelect()!;
    act(() => select.openDropdown());

    expect(
      select
        .findDropdown()
        .findOptions()
        .map((option) => option.getElement().getAttribute('data-value')),
    ).not.toContain('hook_result');
  });
});

describe('a model override in a hook-only profile', () => {
  const runFrom = (profile: string, model: string): RoutingRule => ({
    ...RULE,
    actions: [{ type: 'run_from', start_at: 'extraction', ...(profile ? { profile } : {}), overrides: { 'extraction.model': model } }],
  });
  const renderHookOnly = (rule: RoutingRule, hookOnly = true) => {
    const onSave = vi.fn();
    render(
      <IntlProvider locale="en">
        <HookOnlyProfileContext.Provider value={hookOnly}>
          <RoutingRuleModal
            visible
            rule={rule}
            otherIds={[]}
            queues={[]}
            classes={[]}
            policyClasses={[]}
            profiles={['claims', 'plain-text']}
            currentProfile="claims"
            onSave={onSave}
            onDismiss={vi.fn()}
          />
        </HookOnlyProfileContext.Provider>
      </IntlProvider>,
    );
    return onSave;
  };
  const valueControl = () => modal().findContent().findAttributeEditor()!.findRow(1)!.findField(2)!.findControl()!;
  const REFUSED = 'us.amazon.nova-pro-v1:0 is not allowed in a hook-only profile, and a save is refused: choose LambdaHook.';

  it('offers only LambdaHook, and refuses another model', () => {
    const onSave = renderHookOnly(runFrom('', 'us.amazon.nova-pro-v1:0'));
    save();

    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(REFUSED)).toBeTruthy();
    const select = valueControl().findSelect()!;
    act(() => select.openDropdown());
    expect(
      select
        .findDropdown()
        .findOptions()
        .map((option) => option.getElement().textContent),
    ).toEqual(['us.amazon.nova-pro-v1:0', 'LambdaHook']);
    act(() => select.selectOptionByValue('LambdaHook'));
    save();
    expect(saved(onSave).actions).toEqual([{ type: 'run_from', start_at: 'extraction', overrides: { 'extraction.model': 'LambdaHook' } }]);
  });

  it('follows the rule when the action names the profile being edited', () => {
    const onSave = renderHookOnly(runFrom('claims', 'us.amazon.nova-pro-v1:0'));
    save();
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByText(REFUSED)).toBeTruthy();
  });

  it.each([
    ['the run uses another profile', runFrom('plain-text', 'us.amazon.nova-pro-v1:0'), true],
    ['the profile is not hook-only', runFrom('', 'us.amazon.nova-pro-v1:0'), false],
  ])('takes any model when %s', (_name, rule, hookOnly) => {
    const onSave = renderHookOnly(rule, hookOnly);
    expect(valueControl().findInput()!.findNativeInput().getElement().value).toBe('us.amazon.nova-pro-v1:0');
    save();
    expect(onSave).toHaveBeenCalledTimes(1);
  });
});
