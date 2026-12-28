// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The JSON Editor tab's parser error: a common case reads as a readable reason in the UI's
 * language, not as the browser's English parser message (review of PR 1, C4).
 */
import React from 'react';
import { screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import JSONEditorTab from '../JSONEditorTab';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const FR = {
  'documents.jsonEditor.invalidJson': 'JSON non valide : {detail}',
  'common.jsonError.incomplete': 'Fichier JSON incomplet.',
};

const tab = (
  <JSONEditorTab
    predictionData={{ a: 1 }}
    baselineData={null}
    isReadOnly={false}
    onPredictionChange={vi.fn()}
    showBaseline={false}
    isBaselineAvailable={false}
    loadingEvaluation={false}
  />
);

/** Types a JSON text that stops before its end into the values panel. */
const typeCutOffJson = () => createWrapper().findTextarea()!.setTextareaValue('{"a":');

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the JSON Editor tab’s parser error', () => {
  it('reads as a French reason under fr-CA', async () => {
    renderWithIntl(tab, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    await screen.findByDisplayValue(/"a": 1/);
    typeCutOffJson();
    expect(await screen.findByText('JSON non valide : Fichier JSON incomplet.')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('Unexpected end of JSON input');
  });

  it('reads the English reason under en', async () => {
    renderWithIntl(tab);
    await screen.findByDisplayValue(/"a": 1/);
    typeCutOffJson();
    expect(
      await screen.findByText('Invalid JSON: Incomplete JSON file. The file appears to be cut off or missing closing brackets.'),
    ).toBeInTheDocument();
  });
});
