// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Sync to BDA on a profile's page asks which BDA project to sync to: the linked one by
 * default, a new one, or another given by its ARN. The dialog hands back exactly that.
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));

import BdaSyncConfirmModal, { CREATE_NEW_BDA_PROJECT } from '../BdaSyncConfirmModal';

const LINKED = 'arn:aws:bedrock:us-east-1:111122223333:data-automation-project/linked';

const renderSync = (linkedProjectArn: string | null) => {
  const onConfirm = vi.fn();
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <BdaSyncConfirmModal
        visible
        purpose="sync"
        profileName="lending"
        linkedProjectArn={linkedProjectArn}
        onDismiss={vi.fn()}
        onConfirm={onConfirm}
      />
    </IntlProvider>,
  );
  return onConfirm;
};

const radio = () => createWrapper(document.body).findModal()!.findContent().findRadioGroup()!;

describe('the Sync to BDA dialog', () => {
  it('syncs to the linked project by default', () => {
    const onConfirm = renderSync(LINKED);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Sync' }));

    expect(onConfirm).toHaveBeenCalledWith(LINKED);
  });

  it('creates a new project when none is linked', () => {
    const onConfirm = renderSync(null);
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Sync' }));

    expect(onConfirm).toHaveBeenCalledWith(CREATE_NEW_BDA_PROJECT);
  });

  it('syncs to another project given by its ARN, and needs one first', () => {
    const onConfirm = renderSync(null);
    radio().findInputByValue('existing')!.click();

    const confirm = screen.getByRole('button', { name: 'Confirm Sync' });
    expect(confirm).toBeDisabled();

    const other = 'arn:aws:bedrock:us-east-1:111122223333:data-automation-project/other';
    createWrapper(document.body).findModal()!.findContent().findInput()!.setInputValue(other);
    fireEvent.click(confirm);

    expect(onConfirm).toHaveBeenCalledWith(other);
  });
});
