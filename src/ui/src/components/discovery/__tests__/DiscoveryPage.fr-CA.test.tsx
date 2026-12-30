// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Discovery page under `fr-CA` with a marked catalog: its three tabs and its help panel show
 * only catalog text. The Multiple Documents tab's content is tested with its own panel.
 */

import React from 'react';
import { act, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../../api/discovery-zip-upload', () => ({ uploadDiscoveryZip: vi.fn() }));
vi.mock('../../../graphql/generated', () => ({
  uploadDiscoveryDocument: 'uploadDiscoveryDocument',
  startMultiDocDiscovery: 'startMultiDocDiscovery',
  listDiscoveryJobs: 'listDiscoveryJobs',
  deleteDiscoveryJob: 'deleteDiscoveryJob',
  autoDetectSections: 'autoDetectSections',
  getConfigVersion: 'getConfigVersion',
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket' } }) }));
vi.mock('../../../hooks/use-active-profile-hook-only', () => ({ default: () => false }));

const { versionsHook } = vi.hoisted(() => {
  const versions = [{ versionName: 'production', isActive: true, adminOnlyWrite: false }];
  const options = [{ value: 'production', label: 'production' }];
  return { versionsHook: () => ({ versions, loading: false, getVersionOptions: () => options, fetchVersions: () => undefined }) };
});
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: versionsHook }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, canWrite: true, loading: false, sessionError: false, subject: 'sub-1' }),
}));

import DiscoveryPage from '../DiscoveryPage';
import ToolsPanel from '../tools-panel';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

// Cloudscape's own French built-ins, and the example folder path of the S3 Prefix placeholder.
const BUILT_INS = [
  'Avertissement',
  'Informations',
  'Erreur',
  'Page précédente',
  'Page\u00a01 de toutes les pages',
  'Page suivante',
  'Effacer',
  'production',
  'documents/my-collection/',
];

beforeEach(() => {
  graphql.mockReset();
  graphql.mockImplementation(async () => ({ data: { listDiscoveryJobs: { DiscoveryJobs: [] } } }));
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('DiscoveryPage under fr-CA', () => {
  it('labels its three tabs from the catalog and shows only catalog text on the Single Document and Policy Discovery tabs', async () => {
    const { container } = renderWithIntl(
      <MemoryRouter>
        <DiscoveryPage />
      </MemoryRouter>,
      FR_CA,
    );
    await screen.findByText(/⟦Upload documents above to start discovery analysis.⟧/);
    const tabs = createWrapper(container).findTabs()!;
    expect(tabs.findTabLinks().map((link) => link.getElement().textContent)).toEqual([
      '⟦Single Document⟧',
      '⟦Multiple Documents⟧',
      '⟦Policy Discovery⟧',
    ]);
    expect(textOutsideCatalog(container, { allowed: BUILT_INS, attributes: ['aria-label'] })).toEqual([]);

    act(() => tabs.findTabLinkById('rules')!.click());
    await screen.findByText(/⟦Policy group \(optional\)⟧/);
    expect(textOutsideCatalog(container, { allowed: BUILT_INS, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('Discovery help panel under fr-CA', () => {
  it('shows only catalog text in the Discovery help panel', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, FR_CA);
    await screen.findByText(/⟦Learn more⟧/);
    expect(textOutsideCatalog(container, { allowed: BUILT_INS })).toEqual([]);
    expect(container.textContent).toContain('⟦Features⟧');
  });
});
