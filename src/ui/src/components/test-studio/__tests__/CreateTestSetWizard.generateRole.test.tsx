// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Create test set wizard offers "Generate synthetic documents" only to the groups
 * the generator's API admits for generation, Admin and Author (`canWrite`).
 *
 * A user in Test Studio's other group, Annotator, plus a group outside Admin and
 * Author reaches the wizard. Offering them the tile would open a form whose cost
 * estimate and scenario suggestions the API refuses, so the tile is left out and a
 * line says who can generate.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { render, screen } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const role = { isAdmin: false, canWrite: false };
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../graphql/generated', () => ({
  addTestSet: 'addTestSet',
  addTestSetFromUpload: 'addTestSetFromUpload',
  createEmptyTestSet: 'createEmptyTestSet',
  listBucketFiles: 'listBucketFiles',
  validateTestFileName: 'validateTestFileName',
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-quick-start-available', () => ({ default: () => false }));
vi.mock('../useGenerateSyntheticForm', () => ({
  default: () => ({ fields: null, summary: [], error: '', canSubmit: false, submitting: false, submit: async () => null }),
}));

import CreateTestSetWizard from '../CreateTestSetWizard';

const GENERATE_HINT = 'Generating synthetic documents is available to Admins and Authors.';

const sourceValues = (): string[] => {
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <CreateTestSetWizard visible onDismiss={vi.fn()} onCreated={vi.fn()} generatorAvailable onGenerationStarted={vi.fn()} />
    </IntlProvider>,
  );
  const tiles = createWrapper(document.body).findTiles()!;
  return tiles.findItems().map((item) => (item.findNativeInput().getElement() as HTMLInputElement).value);
};

describe('the generate source in the create wizard', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('is offered to Admins and Authors', () => {
    Object.assign(role, { isAdmin: false, canWrite: true });
    expect(sourceValues()).toContain('generate');
    expect(screen.queryByText(GENERATE_HINT)).toBeNull();
  });

  it('is left out for a user who cannot generate, with a line saying who can', () => {
    Object.assign(role, { isAdmin: false, canWrite: false });
    expect(sourceValues()).not.toContain('generate');
    expect(screen.getByText(GENERATE_HINT)).toBeTruthy();
  });
});
