// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The document table and the shared table helpers under `ko`: with an `intl` for that locale
 * the column headers, the selection labels, the page sizes, the filter count and the pagination
 * labels come from its catalog, and the header's Load button, Download menu and circuit badge
 * render the Korean when the app's provider carries a fixture catalog. What is Korean about it:
 * a count goes through a plural with the one branch Korean has (`other`), which covers 1 as well
 * as 10, with the counter word after the noun (`문서 10개`, `1개 일치`); a label is a noun
 * phrase (`{name} 선택`); a colon attaches to the word before it (`로드: 최신`); and the Submitted
 * cell formats the stored time as `Intl` does for `ko` (year first, 오전/오후).
 */
import React from 'react';
import { screen, waitFor } from '@testing-library/react';
import { createIntl } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatDateTime } from '../../../i18n/format';
import { onIntlError } from '../../../i18n/LocaleProvider';
import { renderHookWithIntl, renderWithIntl } from '../../../test-utils/renderWithIntl';
import { usePaginationLabels } from '../../common/labels';
import { TableNoMatchState, filterCounterText } from '../../common/table';
import {
  COLUMN_DEFINITIONS_MAIN,
  DocumentsCommonHeader,
  LATEST_PERIODS,
  buildPageSizeOptions,
  selectionLabels,
  type MappedDocument,
} from '../documents-table-config';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
// The badge polls the API for the circuit's state; a closed circuit, loaded, is enough here.
vi.mock('../../../hooks/use-circuit-breaker', () => ({
  default: () => ({
    status: { enabled: true, state: 'CLOSED' },
    loading: false,
    error: null,
    pause: vi.fn(),
    resume: vi.fn(),
    probe: vi.fn(),
  }),
}));
// The badge's panel reads the user's role from the API on mount; it is closed throughout.
vi.mock('../../common/CircuitBreakerPanel', () => ({ default: () => null }));

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'documents.table.column.objectStatus': '상태',
  'documents.table.column.testRunId': '테스트 실행',
  'documents.table.selection.item': '{name} 선택',
  'documents.table.selection.group': '문서 선택',
  'documents.table.preferences.pageSizeOption': '{count, plural, other {문서 #개}}',
  'documents.table.load.button': '로드: {period}',
  'documents.table.load.latest': '최신',
  'documents.table.download.label': '다운로드',
  'documents.list.circuit.closed': '서킷: 닫힘',
  'common.pagination.page': '전체 페이지 중 {pageNumber, number}페이지',
  'common.table.filterCount': '{count, plural, other {#개 일치}}',
  'common.table.noMatch.title': '일치 항목 없음',
};
const KO_LOCALE = { locale: 'ko', enabledLocales: ['en', 'ko'], messages: KO } as const;

const ko = createIntl({ locale: 'ko', defaultLocale: 'en', messages: KO, onError: onIntlError });
const en = createIntl({ locale: 'en', defaultLocale: 'en' });

const row = { objectKey: 'a.pdf' } as MappedDocument;
const headerOf = (columns: ReturnType<typeof COLUMN_DEFINITIONS_MAIN>, id: string) => columns.find((c) => c.id === id)?.header;

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the document table helpers under ko', () => {
  it('name the columns from the Korean catalog', () => {
    const columns = COLUMN_DEFINITIONS_MAIN([], 'TEST', false, ko);
    expect(headerOf(columns, 'objectStatus')).toBe('상태');
    expect(headerOf(columns, 'testRunId')).toBe('테스트 실행');
  });

  it('label the row checkboxes as a noun phrase and the page sizes with the counter word after the noun', () => {
    expect(selectionLabels(ko).itemSelectionLabel?.({ selectedItems: [] }, row)).toBe('a.pdf 선택');
    expect(selectionLabels(ko).selectionGroupLabel).toBe('문서 선택');
    expect(buildPageSizeOptions(ko).map((o) => o.label)).toEqual(['문서 10개', '문서 30개', '문서 50개']);
  });

  it('count the filter matches through the one plural branch Korean has, for 1 as for 2', () => {
    // `Intl.PluralRules('ko')` has the single category `other`, so the branch renders for every
    // count; a message written with a `one` branch would be dead text, and the English form of
    // 1 (`1 match`) shows that the two locales really diverge here.
    expect(filterCounterText(ko, 1)).toBe('1개 일치');
    expect(filterCounterText(ko, 2)).toBe('2개 일치');
    expect(filterCounterText(en, 1)).toBe('1 match');
  });

  it('give the pagination labels from the catalog of the active locale', async () => {
    const { result } = renderHookWithIntl(() => usePaginationLabels(), KO_LOCALE);
    // Awaited: the catalog arrives asynchronously, as the chunk does in the browser.
    await waitFor(() => expect(result.current.pageLabel?.(1)).toBe('전체 페이지 중 1페이지'));
  });

  it('render the no-match state in Korean', async () => {
    renderWithIntl(<TableNoMatchState />, KO_LOCALE);
    expect(await screen.findByText('일치 항목 없음')).toBeInTheDocument();
    expect(screen.queryByText('No matches')).toBeNull();
  });

  it('render the Load button, the Download menu and the circuit badge of the header in Korean', async () => {
    renderWithIntl(<DocumentsCommonHeader periodsToLoad={LATEST_PERIODS} />, KO_LOCALE);
    expect(await screen.findByText('로드: 최신')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '다운로드' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '서킷: 닫힘' })).toBeInTheDocument();
    expect(screen.queryByText('Load: Latest')).toBeNull();
  });
});

describe('the Submitted cell under ko', () => {
  /** A fixed instant, stored as the list maps it: the UTC ISO string. */
  const SUBMITTED = new Date(1_700_000_000_000).toISOString();
  const submittedCell = (initialEventTime: string) =>
    COLUMN_DEFINITIONS_MAIN()
      .find((c) => c.id === 'initialEventTime')
      ?.cell({ ...row, initialEventTime });

  it('shows the stored time as Intl formats it for ko, and no time as nothing', async () => {
    const korean = renderWithIntl(submittedCell(SUBMITTED), KO_LOCALE).container;
    const english = renderWithIntl(submittedCell(SUBMITTED)).container;
    const empty = renderWithIntl(submittedCell('')).container;
    // The helper is the oracle: the exact shape of the locale belongs to ICU. One comparison,
    // so a cell that ignores the formatter shows every field it gets wrong. Awaited so the
    // Korean catalog settles inside the test.
    await waitFor(() =>
      expect({ korean: korean.textContent, english: english.textContent, empty: empty.textContent }).toEqual({
        korean: formatDateTime(new Date(SUBMITTED), 'ko'),
        english: formatDateTime(new Date(SUBMITTED), 'en'),
        empty: '',
      }),
    );
    // Not vacuous: the Korean text is not the English text, and it carries the Korean day
    // period the `ko` pattern puts before the hour.
    expect(korean.textContent).not.toBe(english.textContent);
    expect(korean.textContent).toMatch(/오전|오후/);
  });
});
