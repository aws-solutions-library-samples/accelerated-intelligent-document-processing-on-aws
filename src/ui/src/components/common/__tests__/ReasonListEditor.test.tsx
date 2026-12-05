// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The one editor of a queue's reason lists. What has to hold: reasons are added and
 * removed; a new keyed reason's key is filled in from its label until it is edited, and
 * a saved key cannot be changed (routing rules name it); duplicates, a key that breaks
 * the backend's rule and a reroute reason with no target are refused, on the row and
 * through reasonListErrors; a list holds at most 20; and a list that must have one says
 * so when it has none.
 */
import React, { useState } from 'react';
import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { createIntl, IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import ReasonListEditor, {
  keyedReasonItems,
  plainReasonItems,
  reasonListErrors,
  type ReasonListItem,
  type ReasonListKind,
} from '../ReasonListEditor';

const intl = createIntl({ locale: 'en', defaultLocale: 'en' });

const Harness = ({
  kind,
  initial,
  onItems,
  required = false,
  max,
}: {
  kind: ReasonListKind;
  initial: ReasonListItem[];
  onItems: (items: ReasonListItem[]) => void;
  required?: boolean;
  max?: number;
}) => {
  const [items, setItems] = useState(initial);
  return (
    <ReasonListEditor
      kind={kind}
      items={items}
      required={required}
      max={max}
      showErrors
      queueOptions={[{ id: 'fraud', name: 'Fraud' }]}
      onChange={(next) => {
        setItems(next);
        onItems(next);
      }}
    />
  );
};

const renderEditor = (kind: ReasonListKind, initial: ReasonListItem[] = [], extra: { required?: boolean; max?: number } = {}) => {
  const onItems = vi.fn();
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <Harness kind={kind} initial={initial} onItems={onItems} {...extra} />
    </IntlProvider>,
  );
  const editor = () => createWrapper(document.body).findAttributeEditor()!;
  const input = (row: number, column: number) => editor().findRow(row)!.findField(column)!.findControl()!.findInput()!;
  const last = () => onItems.mock.calls.at(-1)![0] as ReasonListItem[];
  return { editor, input, last };
};

describe('ReasonListEditor', () => {
  it('adds and removes reasons', () => {
    const { editor, input, last } = renderEditor('plain', plainReasonItems(['Out of time']));
    act(() => editor().findAddButton().click());
    act(() => input(2, 1).setInputValue('Needs a specialist'));
    expect(last().map((i) => i.label)).toEqual(['Out of time', 'Needs a specialist']);
    act(() => editor().findRow(1)!.findRemoveButton()!.click());
    expect(last().map((i) => i.label)).toEqual(['Needs a specialist']);
  });

  it('fills in a new key from the label until the key is edited, and locks a saved key', () => {
    const { editor, input, last } = renderEditor('keyed', keyedReasonItems([{ key: 'verified', label: 'Verified' }]));
    expect(input(1, 2).findNativeInput().getElement().disabled).toBe(true);
    act(() => editor().findAddButton().click());
    act(() => input(2, 1).setInputValue('Checked by hand'));
    expect(last()[1]).toMatchObject({ key: 'checked_by_hand', label: 'Checked by hand' });
    act(() => input(2, 2).setInputValue('manual'));
    act(() => input(2, 1).setInputValue('Checked by hand, twice'));
    expect(last()[1]).toMatchObject({ key: 'manual', label: 'Checked by hand, twice' });
    expect(input(2, 2).findNativeInput().getElement().disabled).toBe(false);
  });

  it('gives a new key that would repeat one in the list a number', () => {
    const { editor, input, last } = renderEditor('keyed', keyedReasonItems([{ key: 'verified', label: 'Verified' }]));
    act(() => editor().findAddButton().click());
    act(() => input(2, 1).setInputValue('Verified'));
    expect(last()[1].key).toBe('verified_2');
  });

  it('refuses duplicates, a key that breaks the rule and a reroute reason with no target', () => {
    const text = () => createWrapper(document.body).findAttributeEditor()!.getElement().textContent ?? '';
    renderEditor('plain', plainReasonItems(['Out of time', 'Out of time']));
    expect(text()).toContain('This is already in the list.');
    expect(reasonListErrors('plain', plainReasonItems(['A', 'A']), {}, intl)).toBe('This is already in the list.');

    const badKey: ReasonListItem[] = [{ key: 'Bad Key', label: 'Bad key' }];
    expect(reasonListErrors('keyed', badKey, {}, intl)).toMatch(/lowercase letters, digits and _/);
    const noTarget: ReasonListItem[] = [{ key: 'fraud_team', label: 'Fraud team', target: '  ' }];
    expect(reasonListErrors('keyed-target', noTarget, {}, intl)).toBe('Enter where this reason sends the document.');
    expect(reasonListErrors('keyed-target', [{ ...noTarget[0], target: 'Fraud' }], {}, intl)).toBeUndefined();
  });

  it('holds at most 20 reasons', () => {
    const twenty = plainReasonItems(Array.from({ length: 20 }, (_, i) => `Reason ${i}`));
    const { editor } = renderEditor('plain', twenty);
    const add = editor().findAddButton().getElement();
    expect(add.disabled || add.getAttribute('aria-disabled') === 'true').toBe(true);
    expect(editor().getElement().textContent).toContain('Keep it to 20 reasons.');
    expect(reasonListErrors('plain', plainReasonItems(Array.from({ length: 21 }, (_, i) => `R${i}`)), {}, intl)).toBe(
      'Keep it to 20 reasons.',
    );
  });

  it('says a required list needs one reason, and an optional empty one asks none', () => {
    expect(reasonListErrors('plain', [], { required: true }, intl)).toBe('Enter at least one reason.');
    expect(reasonListErrors('keyed', [], {}, intl)).toBeUndefined();
    renderEditor('keyed');
    expect(document.body.textContent).toContain('No reasons. None is asked for this result.');
  });
});
