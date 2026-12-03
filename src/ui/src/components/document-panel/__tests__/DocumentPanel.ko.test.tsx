// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Document Details and the document page's help panel under `ko`: with a fixture catalog a
 * field label, the Status field (through the shared status renderer, which spells the stored
 * `COMPLETED` out as `완료됨`), the configuration source and the malware-scan verdict read Korean,
 * and so do the help panel's heading and a documentation link, which keeps its docs-site `href`.
 * The Submitted field formats the stored time as `Intl` does for `ko`.
 */
import React from 'react';
import { screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatDateTime } from '../../../i18n/format';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

// One value per mocked hook for every render, as in DocumentPanel.layout.test.tsx.
const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  versions: { versions: [], loaded: true, loading: false, error: null },
  config: { mergedConfig: {}, loading: false },
  role: { isAdmin: true, allowedConfigVersions: null, loading: false },
  pricing: { pricing: null, nonChargeableUnits: [], loading: false },
  app: { currentCredentials: null, setErrorMessage: vi.fn(), setSuccessMessage: vi.fn() },
  settings: { settings: {} },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => state.graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => state.versions }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => state.config }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => state.role }));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => state.pricing }));
vi.mock('../../../hooks/use-polling', () => ({ default: () => undefined }));
vi.mock('../../../hooks/use-classification-comparison', () => ({ default: () => null }));
vi.mock('../../../contexts/app', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../contexts/app')>()),
  default: () => state.app,
}));
vi.mock('../../../contexts/settings', () => ({ default: () => state.settings }));
vi.mock('../../sections-panel', () => ({ default: () => null }));
vi.mock('../../pages-panel', () => ({ default: () => null }));
vi.mock('../../chat-panel', () => ({ default: () => null }));
vi.mock('../DocumentVersionsPanel', () => ({ default: () => null }));
vi.mock('../DocumentDownloadModals', () => ({ DownloadOptionsModal: () => null, DownloadProgressModal: () => null }));
vi.mock('../../document-viewer/FileViewer', () => ({ default: () => null }));
vi.mock('../../document-viewer/MarkdownViewer', () => ({ MarkdownReport: () => null }));
vi.mock('../../document-viewer/EvaluationReport', () => ({ default: () => null }));
vi.mock('../../step-function-flow/StepFunctionFlowViewer', () => ({ default: () => null }));
vi.mock('../TroubleshootModal', () => ({ default: () => null }));

import { DocumentAttributes } from '../DocumentPanel';
import DocumentDetailsToolsPanel from '../../document-details/tools-panel';

const DOCS_WEB_UI = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/web-ui/';

const ITEM = {
  objectKey: 'in/a.pdf',
  objectStatus: 'COMPLETED',
  configSource: 'prefix-mapping',
  malwareScanStatus: 'COMPLETED',
  malwareScanResult: 'NO_THREATS_FOUND',
  sections: [],
  pages: [],
};

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'documents.panel.field.status': '상태',
  'documents.panel.field.submitted': '제출 시간',
  'documents.status.completed': '완료됨',
  'documents.configSource.prefixMapping': '접두사 매핑으로 할당됨',
  'documents.malwareScan.clean.label': '정상',
  'helpPanel.documentDetails.title': '문서 세부 정보',
  'helpPanel.documentDetails.docsWebUi': '웹 UI',
};
const KO_LOCALE = { locale: 'ko', enabledLocales: ['en', 'ko'], messages: KO } as const;

/** The key labels of the Document Details fields in `container`, as rendered. */
const keyLabels = (container: ParentNode): Element[] => [...container.querySelectorAll('[class*="key-label"]')];

/** The status indicator text of the Document Details field whose key label reads `label`. */
const statusOfField = (label: string): string | null => {
  const key = keyLabels(document).find((e) => e.textContent === label);
  return key ? createWrapper(key.parentElement!).findStatusIndicator()!.getElement().textContent : null;
};

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('Document Details under ko', () => {
  it('labels a field, spells the status out and reads the configuration source and the malware verdict in Korean', async () => {
    renderWithIntl(<DocumentAttributes item={ITEM as never} versions={[]} />, KO_LOCALE);
    // Awaited: the catalog arrives asynchronously, as the chunk does in the browser.
    expect(await screen.findByText('상태')).toBeInTheDocument();
    expect(statusOfField('상태')).toBe('완료됨');
    expect(screen.getByText('접두사 매핑으로 할당됨')).toBeInTheDocument();
    expect(screen.getByText('정상')).toBeInTheDocument();
    expect(screen.queryByText('COMPLETED')).toBeNull();
    expect(screen.queryByText('Clean')).toBeNull();
  });
});

describe('the Document Details help panel under ko', () => {
  it('reads its heading and a link label from the Korean catalog, the link keeping its docs href', async () => {
    renderWithIntl(<DocumentDetailsToolsPanel />, KO_LOCALE);
    expect(await screen.findByRole('heading', { name: '문서 세부 정보' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '웹 UI' })).toHaveAttribute('href', DOCS_WEB_UI);
    expect(screen.queryByText('Web UI')).toBeNull();
  });
});

describe('the Submitted field under ko', () => {
  /** A fixed instant, stored as the document mapping stores it: the UTC ISO string. */
  const SUBMITTED = new Date(1_700_000_000_000).toISOString();
  const renderSubmitted = (initialEventTime: string, options?: typeof KO_LOCALE) =>
    renderWithIntl(<DocumentAttributes item={{ ...ITEM, initialEventTime } as never} versions={[]} />, options).container;
  /** The value of the field whose key label reads `label` in one render. */
  const fieldIn = (container: HTMLElement, label: string) =>
    keyLabels(container).find((e) => e.textContent === label)?.nextElementSibling?.textContent;

  it('labels the field in Korean and shows the stored time as Intl formats it for ko, and no time as nothing', async () => {
    const korean = renderSubmitted(SUBMITTED, KO_LOCALE);
    const english = renderSubmitted(SUBMITTED);
    const empty = renderSubmitted('');
    // The helper is the oracle: the exact shape of the locale belongs to ICU. One comparison,
    // so a field that ignores the formatter shows every value it gets wrong. Awaited so the
    // Korean catalog settles inside the test, which is also when the label turns Korean.
    await waitFor(() =>
      expect({ korean: fieldIn(korean, '제출 시간'), english: fieldIn(english, 'Submitted'), empty: fieldIn(empty, 'Submitted') }).toEqual({
        korean: formatDateTime(new Date(SUBMITTED), 'ko'),
        english: formatDateTime(new Date(SUBMITTED), 'en'),
        empty: '',
      }),
    );
    // Not vacuous: the Korean text is not the English text.
    expect(fieldIn(korean, '제출 시간')).not.toBe(fieldIn(english, 'Submitted'));
  });
});
