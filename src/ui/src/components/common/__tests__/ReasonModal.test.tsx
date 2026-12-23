// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** A review action that is recorded in history cannot be confirmed without a reason. */

import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';
import { cleanup, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import ReasonModal from '../ReasonModal';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const renderModal = (onConfirm = vi.fn()) => {
  render(
    <ReasonModal
      visible
      header="Skip this item"
      reasons={['Out of time', 'Other (see note)']}
      confirmLabel="Skip"
      onDismiss={() => undefined}
      onConfirm={onConfirm}
    >
      What skipping does.
    </ReasonModal>,
    { wrapper: English },
  );
  const modal = createWrapper(document.body).findModal()!;
  const confirm = () =>
    modal
      .findFooter()!
      .findAllButtons()
      .find((b) => b.getElement().textContent === 'Skip')!
      .click();
  return { modal, confirm, onConfirm };
};

describe('ReasonModal', () => {
  it('refuses to confirm until a reason is chosen', () => {
    const { modal, confirm, onConfirm } = renderModal();
    confirm();
    expect(onConfirm).not.toHaveBeenCalled();
    expect(modal.findContent().getElement().textContent).toContain('Choose a reason.');
  });

  it('confirms with the chosen reason and the trimmed note', () => {
    const { modal, confirm, onConfirm } = renderModal();
    const select = modal.findContent().findSelect()!;
    select.openDropdown();
    select.selectOptionByValue('Out of time');
    modal.findContent().findTextarea()!.setTextareaValue('  back tomorrow  ');
    confirm();
    expect(onConfirm).toHaveBeenCalledWith('Out of time', 'back tomorrow');
  });

  it('sends no note when it is blank', () => {
    const { modal, confirm, onConfirm } = renderModal();
    const select = modal.findContent().findSelect()!;
    select.openDropdown();
    select.selectOptionByValue('Other (see note)');
    modal.findContent().findTextarea()!.setTextareaValue('   ');
    confirm();
    expect(onConfirm).toHaveBeenCalledWith('Other (see note)', undefined);
  });
});

describe('ReasonModal for an action that ends a review', () => {
  const renderWith = (props: Partial<React.ComponentProps<typeof ReasonModal>>) => {
    const onConfirm = vi.fn();
    render(
      <ReasonModal
        visible
        header="Finish"
        reasons={[]}
        confirmLabel="Confirm"
        onDismiss={() => undefined}
        onConfirm={onConfirm}
        {...props}
      />,
      { wrapper: English },
    );
    const modal = createWrapper(document.body).findModal()!;
    const confirm = () =>
      modal
        .findFooter()!
        .findAllButtons()
        .find((b) => b.getElement().textContent === 'Confirm')!
        .click();
    return { modal, confirm, onConfirm };
  };

  it("offers keyed entries by their label, with a description, and sends the entry's key", () => {
    const { modal, confirm, onConfirm } = renderWith({
      reasons: [
        { value: 'fraud_team', label: 'Reroute to Fraud team', description: 'Fraud team' },
        { value: 'verified', label: 'Verified' },
      ],
    });
    const select = modal.findContent().findSelect()!;
    select.openDropdown();
    expect(
      select
        .findDropdown()
        .findOptions()
        .map((o) => o.getElement().textContent),
    ).toEqual(['Reroute to Fraud teamFraud team', 'Verified']);
    select.selectOptionByValue('fraud_team');
    confirm();
    expect(onConfirm).toHaveBeenCalledWith('fraud_team', undefined);
  });

  it('asks no reason when the list is empty, says so, and confirms without one', () => {
    const { modal, confirm, onConfirm } = renderWith({ reasons: [] });
    expect(modal.findContent().findSelect()).toBeNull();
    expect(modal.findContent().getElement().textContent).toContain('This queue lists no reasons for this action, so none is asked.');
    confirm();
    expect(onConfirm).toHaveBeenCalledWith(undefined, undefined);
  });

  it('labels the note "Review note" for an action that ends a review, and "Note" otherwise', () => {
    const labels = () =>
      createWrapper(document.body)
        .findAllFormFields()
        .map((f) => f.findLabel()?.getElement().textContent);
    renderWith({ reasons: ['Out of time'], noteLabel: 'reviewNote' });
    expect(labels()).toContain('Review note');
    cleanup();
    renderWith({ reasons: ['Out of time'] });
    expect(labels()).toContain('Note');
    expect(labels()).not.toContain('Review note');
  });
});
