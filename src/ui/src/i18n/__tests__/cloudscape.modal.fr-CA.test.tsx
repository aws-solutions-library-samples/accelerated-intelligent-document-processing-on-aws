// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import Modal from '@cloudscape-design/components/modal';
import { screen } from '@testing-library/react';
import { createIntl } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../test-utils/renderWithIntl';
import { cloudscapeOverrides, EMPTY_CLOUDSCAPE_MESSAGES } from '../cloudscape';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));

const ID = 'cloudscape.modal.closeAriaLabel';
const FR_LABEL = 'Fermer la boîte de dialogue';
// Cloudscape's own bundle text, which the override replaces.
const CLOUDSCAPE_FR = 'Fermer le modal';
const CLOUDSCAPE_KO = '모달 닫기';

const dialog = (props: { closeAriaLabel?: string } = {}): React.JSX.Element => (
  <Modal visible onDismiss={() => {}} header="Titre" {...props}>
    corps
  </Modal>
);

describe('Modal close label override', () => {
  it("under fr-CA, a Modal with no closeAriaLabel gets the catalog text instead of Cloudscape's", async () => {
    renderWithIntl(dialog(), { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: { [ID]: FR_LABEL } });
    expect(await screen.findByRole('button', { name: FR_LABEL })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: CLOUDSCAPE_FR })).toBeNull();
  });

  it('under fr-CA, a Modal with its own closeAriaLabel keeps it', async () => {
    renderWithIntl(dialog({ closeAriaLabel: 'Fermer le message' }), {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { [ID]: FR_LABEL },
    });
    expect(await screen.findByRole('button', { name: 'Fermer le message' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: FR_LABEL })).toBeNull();
  });

  it("under fr-CA with no translation in the catalog, Cloudscape's own French stays", async () => {
    renderWithIntl(dialog(), { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: { other: 'x' } });
    expect(await screen.findByRole('button', { name: CLOUDSCAPE_FR })).toBeInTheDocument();
  });

  it("under ko without the id in its catalog, Cloudscape's Korean stays", async () => {
    renderWithIntl(dialog(), { locale: 'ko', enabledLocales: ['en', 'ko'], messages: { other: 'x' } });
    expect(await screen.findByRole('button', { name: CLOUDSCAPE_KO })).toBeInTheDocument();
  });

  it('under en, no override exists and the Modal has no close label of its own', () => {
    const intl = createIntl({ locale: 'en', messages: { [ID]: 'x' } });
    expect(cloudscapeOverrides('en', intl)).toBe(EMPTY_CLOUDSCAPE_MESSAGES);
    renderWithIntl(dialog(), { locale: 'en' });
    expect(screen.queryByRole('button', { name: FR_LABEL })).toBeNull();
  });
});
