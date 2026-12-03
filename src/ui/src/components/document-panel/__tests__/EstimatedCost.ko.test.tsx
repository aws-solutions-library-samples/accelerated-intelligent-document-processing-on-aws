// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Reports › Estimated Cost under `ko`: with a fixture catalog the dialog's title and Close
 * button, the cost table's headers, the None and N/A cells of an unpriced line, a phase's
 * subtotal row, the total row and each phase's prompt-cache note read Korean. What is Korean
 * about the numbers: `US$` goes before the amount with no space (`US$0.0123`), a percent sign
 * attaches to its number (`89%`), thousands group with a comma (`1,234`), a counter word
 * attaches to its number and the one plural branch renders for 1 request as for 2 (`요청 1건`,
 * `요청 2건`), and a parenthesis attaches to the word before it (`예상 비용(페이지당: …)`). The
 * paired particle the catalog writes after a value it cannot know (`{share}을(를)`) renders as
 * written. Metering contexts, services, units and model ids stay as metered, and the table
 * reads the stack's pricing into its lookup once, whatever the language does.
 */
import React from 'react';
import { screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatUsDollars } from '../../../i18n/format';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { formatUnitCostUsd } from '../../test-studio/formatCost';

// One value per mocked hook for every render: the table re-derives its price lookup whenever
// `pricing` changes identity, so a fresh object per call never settles. `lookups` records each
// time a panel reads the pricing into its lookup.
const state = vi.hoisted(() => {
  const ready = {
    // 0.000082 per input token of the extraction model; nothing for the classification model.
    pricing: { pricing: [{ name: 'bedrock/us.anthropic.claude-sonnet-4-6', units: [{ name: 'inputTokens', price: '0.000082' }] }] },
    nonChargeableUnits: {},
    loading: false,
  };
  const loadingPricing = { pricing: null, nonChargeableUnits: {}, loading: true };
  return { ready, loadingPricing, pricing: ready as typeof ready | typeof loadingPricing, lookups: vi.fn() };
});

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => state.pricing }));
vi.mock('../../pricing-layout/price-format', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../pricing-layout/price-format')>();
  return {
    ...actual,
    toPricingLookup: (pricing: unknown) => {
      state.lookups(pricing);
      return actual.toPricingLookup(pricing);
    },
  };
});

import EstimatedCostModal from '../EstimatedCostModal';
import MeteringTable from '../MeteringTable';

const PRICED_MODEL = 'us.anthropic.claude-sonnet-4-6';
const UNPRICED_MODEL = 'us.anthropic.claude-sonnet-4-5';

const METERING = {
  // No price for this model, so each of its lines is unpriced. Nothing read from or written to
  // the cache, over one request: the phase's note says the cache point never cached.
  [`Classification/bedrock/${UNPRICED_MODEL}`]: { inputTokens: 949, cacheReadInputTokens: 0, requests: 1 },
  // 150 input tokens at 0.000082 each, 0.0123, the document's only cost. 1,234 of its 1,384 input
  // tokens were read from the cache, over two requests.
  [`Extraction/bedrock/${PRICED_MODEL}`]: { inputTokens: 150, cacheReadInputTokens: 1234, requests: 2 },
};

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'documents.estimatedCost.title': '예상 비용(페이지당: {cost})',
  'common.reportModal.close': '닫기',
  'documents.estimatedCost.loadingPricing': '요금 데이터 로드 중...',
  'documents.estimatedCost.column.context': '컨텍스트',
  'documents.estimatedCost.column.serviceApi': '서비스/API',
  'documents.estimatedCost.column.unit': '단위',
  'documents.estimatedCost.column.value': '값',
  'documents.estimatedCost.column.unitCost': '단가',
  'documents.estimatedCost.column.cost': '예상 비용',
  'documents.estimatedCost.unpricedUnitCost': '없음',
  'documents.estimatedCost.unpricedCost': '해당 없음',
  'documents.estimatedCost.subtotal': '{context} 소계',
  'documents.estimatedCost.total': '합계',
  'documents.estimatedCost.costCell': '{label}: {cost}',
  'common.promptCache.headline.caching': '프롬프트 캐시: 캐싱 중(입력의 {share, number, ::percent}을(를) 캐시에서 읽음)',
  'common.promptCache.headline.neverCached': '프롬프트 캐시: 캐시되지 않음 — 캐시 포인트가 작동하지 않음',
  'common.promptCache.countsOverRequests':
    '요청 {requests, plural, other {#건}} 동안 읽기 {read, number} · 쓰기 {written, number} · 캐시되지 않은 입력 토큰 {uncached, number}',
  'common.promptCache.detail.neverCachedPhase':
    '{counts}. 이 단계에서 모델에 도달한 캐시 포인트가 없거나 프롬프트 접두사가 {floor}보다 작습니다.',
  'common.promptCache.floorWithMinimum': '{models}의 최소 캐시 가능 접두사 {min, number}토큰',
};
const KO_LOCALE = { locale: 'ko', enabledLocales: ['en', 'ko'], messages: KO } as const;

/** Each body row of the cost table, as the text of its cells (the header row has none). */
const bodyRows = () =>
  within(screen.getByRole('table'))
    .getAllByRole('row')
    .map((row) =>
      within(row)
        .queryAllByRole('cell')
        .map((cell) => cell.textContent),
    )
    .filter((cells) => cells.length > 0);

const columnHeaders = () =>
  createWrapper()
    .findTable()!
    .findColumnHeaders()
    .map((header) => header.getElement().textContent);

const modal = () => createWrapper().findModal()!;

beforeEach(() => {
  state.lookups.mockClear();
});

afterEach(() => {
  state.pricing = state.ready;
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('Reports › Estimated Cost under ko', () => {
  it('titles the dialog with US$ before the cost per page and the parenthesis attached, and its Close button in Korean', async () => {
    renderWithIntl(<EstimatedCostModal meteringData={METERING} pageCount={1} onDismiss={() => undefined} />, KO_LOCALE);
    // Awaited: the catalog arrives asynchronously, as the chunk does in the browser.
    expect(await screen.findByText('닫기')).toBeInTheDocument();
    expect(modal().findHeader().getElement().textContent).toBe('예상 비용(페이지당: US$0.0123)');
    expect(modal().findFooter()!.findButton()!.getElement().textContent).toBe('닫기');
  });

  it('reads the headers, the unpriced cells, the subtotal and total rows in Korean, and the metering as metered', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, KO_LOCALE);
    expect(await screen.findByText('컨텍스트')).toBeInTheDocument();
    expect(columnHeaders()).toEqual(['컨텍스트', '서비스/API', '단위', '값', '단가', '예상 비용']);
    const rows = bodyRows();
    // An unpriced line: None and N/A in Korean; its context, service, unit and value as metered.
    expect(rows).toContainEqual(['Classification', `bedrock/${UNPRICED_MODEL}`, 'inputTokens', '949', '없음', '해당 없음']);
    expect(rows).toContainEqual([
      'Extraction',
      `bedrock/${PRICED_MODEL}`,
      'inputTokens',
      '150',
      formatUnitCostUsd(0.000082, 'ko'),
      formatUsDollars(0.0123, 'ko', { fractionDigits: 4 }),
    ]);
    // Korean keeps the Western digits and puts US$ first, so the amount reads as in English.
    expect(formatUsDollars(0.0123, 'ko', { fractionDigits: 4 })).toBe('US$0.0123');
    const costCells = rows.map((cells) => cells[5]);
    expect(costCells).toContain('Extraction 소계: US$0.0123');
    expect(costCells).toContain('합계: US$0.0123');
    expect(screen.queryByText('None')).toBeNull();
    expect(screen.queryByText('N/A')).toBeNull();
  });

  it("words each phase's prompt-cache note in Korean, with an attached percent, comma grouping and the counter word for 1 and for 2", async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, KO_LOCALE);
    expect(await screen.findByText('컨텍스트')).toBeInTheDocument();
    // Extraction read most of its input from the cache: `89%` with no space, and the paired
    // particle the catalog writes after a value it cannot know, rendered as written.
    expect(screen.getByText('프롬프트 캐시: 캐싱 중(입력의 89%을(를) 캐시에서 읽음)')).toBeInTheDocument();
    expect(screen.getByText('요청 2건 동안 읽기 1,234 · 쓰기 0 · 캐시되지 않은 입력 토큰 150')).toBeInTheDocument();
    // Classification never cached, over one request: the same `other` branch renders `1건`;
    // the model id stays as metered and the token floor groups with a comma.
    expect(screen.getByText('프롬프트 캐시: 캐시되지 않음 — 캐시 포인트가 작동하지 않음')).toBeInTheDocument();
    expect(
      screen.getByText(
        `요청 1건 동안 읽기 0 · 쓰기 0 · 캐시되지 않은 입력 토큰 949. 이 단계에서 모델에 도달한 캐시 포인트가 없거나 프롬프트 접두사가 ${UNPRICED_MODEL}의 최소 캐시 가능 접두사 1,024토큰보다 작습니다.`,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Prompt cache/)).toBeNull();
  });

  it('says in Korean that the pricing is loading', async () => {
    state.pricing = state.loadingPricing;
    renderWithIntl(<MeteringTable meteringData={METERING} />, KO_LOCALE);
    expect(await screen.findByText('요금 데이터 로드 중...')).toBeInTheDocument();
  });

  // The catalog arrives after the first render, as a new `intl`; neither that nor a language
  // switch may read the pricing into the table's lookup again.
  it('reads the pricing once, and a switch back to English rewords the table without reading it again', async () => {
    const view = renderWithIntl(<MeteringTable meteringData={METERING} />, KO_LOCALE);
    expect(await screen.findByText('컨텍스트')).toBeInTheDocument();
    expect(screen.getByText(/^프롬프트 캐시: 캐싱 중/)).toBeInTheDocument();
    expect(state.lookups).toHaveBeenCalledTimes(1);
    view.setLocale('en');
    await waitFor(() => expect(screen.getByText('Context')).toBeInTheDocument());
    expect(screen.getByText('Prompt cache: caching (89% of input read from cache)')).toBeInTheDocument();
    expect(state.lookups).toHaveBeenCalledTimes(1);
  });
});
