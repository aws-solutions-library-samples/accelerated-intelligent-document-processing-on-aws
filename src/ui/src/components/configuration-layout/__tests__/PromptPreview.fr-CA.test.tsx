// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Preview prompts panel under `fr-CA` with a marked catalog: the warning above the Extraction step
 * names the settings it talks about (Forced Tool, repeat the schema, Multi-instance Sections and its
 * detection) with catalog text, the way the settings form names them. What the model receives (the
 * `Expected Schema:` label, the tool description, the class listings) stays English by design, and
 * configuration keys and code terms stay as they are.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import PromptPreview from '../PromptPreview';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const CLASS = {
  $id: 'Invoice',
  type: 'object',
  description: 'A commercial invoice',
  'x-aws-idp-multi-instance': true,
  properties: { total: { type: 'number', description: 'Amount due' } },
};

const config = (extraction: Record<string, unknown>) => ({
  classes: [CLASS],
  extraction: {
    model: 'us.anthropic.claude-sonnet-5',
    system_prompt: 'You are a document extraction expert.',
    task_prompt: 'Extract {DOCUMENT_CLASS} from {DOCUMENT_TEXT}',
    ...extraction,
  },
});

const showExtraction = async () => {
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { expanded: false, name: /⟦Processing Step⟧/i }));
  await user.click(await screen.findByRole('option', { name: /⟦Extraction⟧/ }));
};

describe('PromptPreview setting names under fr-CA', () => {
  it('names Forced Tool, Multi-instance Sections and its detection from the catalog', async () => {
    renderWithIntl(
      <PromptPreview
        formValues={config({ mode: 'simple', forced_tool: { enabled: true }, multi_instance_detection: { enabled: true } })}
      />,
      FR_CA,
    );
    await showExtraction();
    expect((await screen.findByText('⟦Schema Enforcement: Forced Tool⟧')).tagName).toBe('STRONG');
    expect(screen.getByText('⟦Multi-instance Sections⟧').tagName).toBe('STRONG');
    expect(screen.getByText('⟦Multi-instance Section Detection⟧').tagName).toBe('STRONG');
  });

  it('names the repeat-the-schema setting from the catalog, and keeps the prompt label English', async () => {
    renderWithIntl(<PromptPreview formValues={config({ mode: 'advanced' })} />, FR_CA);
    await showExtraction();
    expect((await screen.findByText("⟦Repeat the document schema in the agent's system prompt⟧")).tagName).toBe('STRONG');
    // The block label is what the backend writes into the prompt: not a message.
    expect(screen.getAllByText('Expected Schema:').length).toBeGreaterThan(0);
  });
});
