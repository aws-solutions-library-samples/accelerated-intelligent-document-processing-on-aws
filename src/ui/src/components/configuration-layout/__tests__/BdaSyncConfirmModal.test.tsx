// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Sync blueprints to project on a profile's page asks which blueprint project to sync to:
 * the linked one by default, a new one, or another given by its ARN. The dialog hands back
 * exactly that, names the Blueprint service the profile selects, and the request it leads
 * to is sent as syncBlueprints.
 */

import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...args: unknown[]) => state.graphql(...args) }) }));

import BdaSyncConfirmModal, { CREATE_NEW_BDA_PROJECT, requestBdaSync } from '../BdaSyncConfirmModal';
import type { BlueprintService } from '../../../utils/blueprint-mode';

const LINKED = 'arn:aws:bedrock:us-east-1:111122223333:data-automation-project/linked';

const renderSync = (linkedProjectArn: string | null, service?: BlueprintService) => {
  const onConfirm = vi.fn();
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <BdaSyncConfirmModal
        visible
        purpose="sync"
        profileName="lending"
        linkedProjectArn={linkedProjectArn}
        service={service}
        onDismiss={vi.fn()}
        onConfirm={onConfirm}
      />
    </IntlProvider>,
  );
  return onConfirm;
};

const radio = () => createWrapper(document.body).findModal()!.findContent().findRadioGroup()!;

describe('the Sync blueprints to project dialog', () => {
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

  it('names Amazon Bedrock Data Automation when the profile selects no service', () => {
    renderSync(null);
    const content = createWrapper(document.body).findModal()!.findContent().getElement().textContent;

    expect(content).toContain('as blueprints in Amazon Bedrock Data Automation for version');
    expect(content).toContain('A new Amazon Bedrock Data Automation project will be created automatically');
    radio().findInputByValue('existing')!.click();
    expect(createWrapper(document.body).findModal()!.findContent().findInput()!.findNativeInput().getElement().placeholder).toBe(
      'arn:aws:bedrock:us-east-1:123456789012:data-automation-project/...',
    );
  });

  it('names Amazon Textract Insights, and shows its project ARN shape, when the profile selects it', () => {
    renderSync(null, 'textract-insights');
    const content = createWrapper(document.body).findModal()!.findContent().getElement().textContent;

    expect(content).toContain('as blueprints in Amazon Textract Insights for version');
    expect(content).toContain('A new Amazon Textract Insights project will be created automatically');
    expect(content).not.toContain('Bedrock');
    radio().findInputByValue('existing')!.click();
    expect(createWrapper(document.body).findModal()!.findContent().findInput()!.findNativeInput().getElement().placeholder).toBe(
      'arn:aws:textract:us-east-1:123456789012:project/...',
    );
  });
});

describe('requestBdaSync', () => {
  it('sends the syncBlueprints operation and reads its answer', async () => {
    state.graphql.mockResolvedValue({ data: { syncBlueprints: { success: true, message: 'ok' } } });

    const result = await requestBdaSync({ versionName: 'lending', direction: 'idp_to_bda' });

    const { query, variables } = state.graphql.mock.calls[0][0] as { query: string; variables: Record<string, unknown> };
    expect(query).toContain('mutation SyncBlueprints(');
    expect(query).toContain('syncBlueprints(');
    expect(query).not.toContain('syncBdaIdp');
    expect(variables).toEqual({ versionName: 'lending', direction: 'idp_to_bda', syncMode: 'replace', saveArn: true });
    expect(result).toEqual({ success: true, message: 'ok' });
  });
});
