// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Publish version dialog under `fr-CA`, rendered from the marked catalog: every text it
 * shows comes from the catalog, apart from the set's name, the version number and the server's
 * reason for a failed publish. Checked with the next version known and unknown, the set's size
 * known and unknown, an empty set, a failed attempt, and the active reference cleared.
 */
import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import PublishVersionModal from '../PublishVersionModal';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const SERVER_REASON = 'Request timed out';
/** Fixture data, and Cloudscape's French built-ins: the modal close button and the Alert icons. */
const ALLOWED = ['bank-statements', SERVER_REASON, 'Fermer le modal', 'Informations', 'Avertissement'];

const renderDialog = (props: Partial<React.ComponentProps<typeof PublishVersionModal>> = {}) =>
  renderWithIntl(
    <PublishVersionModal
      visible
      testSetId="bank-statements"
      documentCount={12}
      latestVersion={2}
      submitting={false}
      onDismiss={vi.fn()}
      onConfirm={vi.fn()}
      {...props}
    />,
    FR_CA,
  );

const outside = () => textOutsideCatalog(document.body, { allowed: ALLOWED, attributes: ['aria-label'] });

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Publish version dialog under fr-CA', () => {
  it('takes the dialog with the next version and the set size from the catalog', async () => {
    renderDialog();
    await screen.findByText(/⟦Publish version ⟧3⟦ of ⟧bank-statements/);
    expect(screen.getByText(/⟦ documents⟧/)).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/⟦Defaults to v⟧3/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the dialog with the next version and the set size unknown from the catalog', async () => {
    renderDialog({ latestVersion: null, documentCount: null });
    await screen.findByText(/⟦Publish a version of ⟧bank-statements/);
    expect(screen.getByText(/⟦Records a numbered version of this test set and copies/)).toBeInTheDocument();
    expect(screen.getByPlaceholderText(/⟦e\.g\. reviewed by finance⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the empty set warning, the failed attempt and the cleared reference note from the catalog', async () => {
    renderDialog({ documentCount: 0, error: SERVER_REASON });
    await screen.findByText(/⟦This test set has no documents\. Add documents before publishing a version\.⟧/);
    expect(screen.getByText(/⟦This publish did not complete⟧/)).toBeInTheDocument();
    expect(screen.getByText(/Request timed out⟦ It may still be running/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox', { name: /⟦Make this the active reference⟧/ }));
    await screen.findByText(/⟦The set's reference point is left where it is/);
    expect(outside()).toEqual([]);
  });
});
