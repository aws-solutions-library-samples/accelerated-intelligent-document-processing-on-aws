// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * A test-set item's edit page under `fr-CA`, over the real model and adapter, with the real
 * catalog: the five texts it takes from Test Studio's annotation-edit-flags.ts read French. They
 * were English in every language before this change (#2267): the version badge and its hover text while a draft
 * version is open, the bold "Save keeps a draft" and its body while none is open, and the
 * closing sentence of the notice on a document whose ground truth was authored. A switch to
 * English shows today's English.
 */
import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { createIntl } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  app: { setErrorMessage: vi.fn(), setSuccessMessage: vi.fn(), user: { username: 'annotator' } },
  settings: { settings: { TestSetBucket: 'test-set-bucket' } },
  role: {
    isAdmin: false,
    isAuthor: false,
    isReviewer: false,
    isAnnotator: true,
    canAnnotate: true,
    canWorkTestSetQueues: true,
    loading: false,
    allowedConfigVersions: null,
  },
  pages: { pages: [], isLoading: false, error: null, previewUnavailable: false },
  configuration: { mergedConfig: null },
  versions: { versions: [] },
  controller: { save: vi.fn(), discard: vi.fn(), isDirty: vi.fn() },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => state.graphql(...a) }) }));
vi.mock('../../../contexts/app', () => ({ default: () => state.app }));
vi.mock('../../../contexts/settings', () => ({ default: () => state.settings }));
vi.mock('../../../hooks/use-review-work', () => ({ useOptionalReviewWork: () => null }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => state.role }));
vi.mock('../../../hooks/use-test-doc-pages', () => ({ default: () => state.pages }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => state.configuration }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => state.versions }));
vi.mock('../../review-queues/ReviewQueuesLayout', () => ({
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('../SectionEditor', () => ({
  default: (props: { controllerRef: { current: unknown } }) => {
    props.controllerRef.current = state.controller;
    return <div data-testid="editor" />;
  },
}));

import frCA from '../../../i18n/fr-CA.json';
import { getAnnotationQueueDocument } from '../../../graphql/generated';
import TestSetItemEdit from '../TestSetItemEdit';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR });
const F = 'testStudio.annotationEditFlags';
const processChanges = french.formatMessage({ id: 'common.labels.processChanges' });

const DOC_KEY = 'in/doc.pdf';
/** The queue's open draft version, if any, and the document's own fields. */
const server: { draft: { draftVersion: number; baseVersion: number } | null; doc: Record<string, unknown> } = { draft: null, doc: {} };
const queueReply = () => ({
  data: {
    getAnnotationQueue: {
      testSetId: 'ts-1',
      name: 'Set A',
      releaseReasons: ['Out of time'],
      draftVersion: server.draft?.draftVersion ?? null,
      baseVersion: server.draft?.baseVersion ?? null,
      documents: [
        {
          objectKey: DOC_KEY,
          inputKey: `ts-1/input/${DOC_KEY}`,
          claimedByMe: true,
          assignedTo: 'annotator@example.com',
          reviewed: false,
          skipped: false,
          labelSource: 'draft-machine',
          reviewObjectKey: `run/${DOC_KEY}`,
          alertCount: 0,
          sections: [{ sectionId: '1', baselineKey: `ts-1/baseline/${DOC_KEY}/sections/1/result.json`, pageIndices: [0] }],
          draftSections: [],
          ...server.doc,
        },
      ],
    },
  },
});

const renderPage = () =>
  renderWithIntl(
    <MemoryRouter initialEntries={['/']}>
      <TestSetItemEdit testSetId="ts-1" objectKey={DOC_KEY} />
    </MemoryRouter>,
    { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR },
  );

const bodyText = () => (document.body.textContent ?? '').replace(/\s+/g, ' ');
/** The text a message renders on the page: no-break spaces and line breaks read as plain spaces. */
const shown = (text: string) => text.replace(/\s+/g, ' ');

beforeEach(() => {
  document.body.innerHTML = '';
  server.draft = null;
  server.doc = {};
  state.graphql
    .mockReset()
    .mockImplementation(async ({ query }: { query: unknown }) => (query === getAnnotationQueueDocument ? queueReply() : { data: {} }));
  state.controller.isDirty.mockReset().mockReturnValue(false);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('a test-set item’s edit page under fr-CA, the texts from Test Studio', () => {
  it('reads the version badge and its hover text while a draft version is open', async () => {
    server.draft = { baseVersion: 1, draftVersion: 2 };
    renderPage();
    const badgeText = french.formatMessage({ id: `${F}.versionBadge` }, { baseVersion: 1, draftVersion: 2 });
    const badge = await screen.findByText(badgeText);
    const popover = createWrapper(document.body)
      .findAllPopovers()
      .find((p) => p.findTrigger().getElement().contains(badge));
    if (!popover) throw new Error('no badge popover');
    act(() => popover.findTrigger().click());
    const hover = french.formatMessage({ id: `${F}.draftBadgeHover` }, { baseVersion: 1, draftVersion: 2 });
    expect(hover).not.toBe('Corrections go into version v2; v1 is preserved.');
    await waitFor(() => expect(bodyText()).toContain(shown(hover)));
  });

  it('reads the Save-keeps-a-draft notice while no draft version is open', async () => {
    renderPage();
    const header = french.formatMessage({ id: `${F}.draftPromptHeader` });
    const body = french.formatMessage({ id: `${F}.draftPromptBody` }, { processChanges });
    await waitFor(() => expect(bodyText()).toContain(shown(`${header}. ${body}`)));
    expect(header).not.toBe('Save keeps a draft');
    expect(bodyText()).not.toContain('Save keeps a draft');
  });

  it('reads the closing sentence of the authored-ground-truth notice, and follows a switch to English', async () => {
    server.doc = { reviewObjectKey: null, labelSource: 'uploaded' };
    const view = renderPage();
    const suffix = french.formatMessage({ id: `${F}.groundTruthCanSave` }, { processChanges });
    await waitFor(() => expect(bodyText()).toContain(shown(suffix)));
    expect(bodyText()).not.toContain('Save keeps your changes');
    view.setLocale('en');
    await waitFor(() =>
      expect(bodyText()).toContain('Save keeps your changes; Process Changes writes the ground truth and counts the document as reviewed.'),
    );
  });
});
