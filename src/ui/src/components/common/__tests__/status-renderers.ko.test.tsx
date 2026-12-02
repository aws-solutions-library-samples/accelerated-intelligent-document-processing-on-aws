// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Status and Review Status labels under `ko`: with an `intl` for that locale a stored
 * status value is spelled out from its catalog (`COMPLETED` reads `완료됨`, `HITL_IN_PROGRESS`
 * reads `사람 검토 진행 중`, the term the Korean glossary chose for human review), an id the
 * fixture lacks falls back to the stored value, a value the UI does not know is shown as it is
 * in every language, and the review status keeps its link under the Korean label.
 */

import { render, screen } from '@testing-library/react';
import { createIntl } from 'react-intl';
import { afterEach, describe, expect, it } from 'vitest';

import { onIntlError } from '../../../i18n/LocaleProvider';
import { renderHitlStatus } from '../hitl-status-renderer';
import { renderObjectStatus, statusLabel } from '../object-status-renderer';

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'documents.status.hitlInProgress': '사람 검토 진행 중',
  'documents.status.completed': '완료됨',
  'documents.status.queued': '대기 중',
  'documents.status.unknown': '알 수 없음',
  'documents.reviewStatus.inReview': '검토 중',
  'documents.reviewStatus.inReviewLinkAriaLabel': '검토 중: 검토 대기열 항목 열기',
  'documents.reviewStatus.completed': '검토 완료',
};

const intl = createIntl({ locale: 'ko', defaultLocale: 'en', messages: KO, onError: onIntlError });

const inReview = { hitlStatus: 'in_review', hitlTriggered: true };

afterEach(() => {
  document.body.innerHTML = '';
});

describe('the document status labels under ko', () => {
  it('spell a stored value out from the Korean catalog', () => {
    expect(statusLabel('HITL_IN_PROGRESS', intl)).toBe('사람 검토 진행 중');
    expect(statusLabel('COMPLETED', intl)).toBe('완료됨');
    expect(statusLabel('QUEUED', intl)).toBe('대기 중');
    expect(statusLabel('', intl)).toBe('알 수 없음');
    expect(statusLabel(null, intl)).toBe('알 수 없음');
  });

  it('fall back to the stored value for an id the catalog lacks', () => {
    expect(statusLabel('FAILED', intl)).toBe('FAILED');
  });

  it('show a value the UI does not know as it is, in every language', () => {
    expect(statusLabel('SOMETHING_NEW', intl)).toBe('SOMETHING_NEW');
    expect(statusLabel('SOMETHING_NEW')).toBe('SOMETHING_NEW');
  });

  it('render the Korean label inside the status indicator', () => {
    render(renderObjectStatus('HITL_IN_PROGRESS', intl));
    expect(screen.getByText('사람 검토 진행 중')).toBeInTheDocument();
    expect(screen.queryByText('HITL_IN_PROGRESS')).toBeNull();
  });
});

describe('the review status labels under ko', () => {
  it('render the Korean label, linked or not', () => {
    render(renderHitlStatus(inReview, undefined, intl));
    expect(screen.getByText('검토 중')).toBeInTheDocument();
    expect(screen.queryByRole('link')).toBeNull();
    render(renderHitlStatus({ hitlStatus: 'complete', hitlTriggered: true }, undefined, intl));
    expect(screen.getByText('검토 완료')).toBeInTheDocument();
  });

  it('keep the link to the review queue item under the Korean label, with the colon attached', () => {
    render(renderHitlStatus(inReview, '#/documents/doc.pdf/edit', intl));
    const link = screen.getByRole('link', { name: '검토 중: 검토 대기열 항목 열기' });
    expect(link).toHaveAttribute('href', '#/documents/doc.pdf/edit');
    expect(screen.getByText('검토 중')).toBeInTheDocument();
  });
});
