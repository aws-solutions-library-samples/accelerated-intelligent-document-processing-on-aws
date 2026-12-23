// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * One list of a document's history. What has to hold: the first page is read for the
 * document and the kind, newest first, only once the list is enabled; a page that kept
 * no entry is followed by itself, up to three more pages, and the rest is left to Load
 * more; Load more appends the next page and the loaded rows stay sorted by time; a
 * refused page token keeps the rows and says so, and restarting reads the first page
 * again; any other failure is an error, never an empty list.
 */

import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const listDocumentHistory = vi.fn();
vi.mock('../history-api', () => ({ listDocumentHistory: (...a: unknown[]) => listDocumentHistory(...a) }));

import { MAX_AUTO_CONTINUES, useDocumentHistory } from '../use-document-history';

const entry = (id: string, at: string, over: Record<string, unknown> = {}) => ({
  id,
  at,
  event: 'claimed',
  actor: 'ann@example.com',
  source: 'queue',
  legacy: false,
  ...over,
});
const page = (entries: unknown[], nextToken: string | null = null) => ({ entries, nextToken });
const tokensRead = () => listDocumentHistory.mock.calls.map((c) => c[0].nextToken);

beforeEach(() => {
  listDocumentHistory.mockReset();
});

describe('useDocumentHistory', () => {
  it('reads nothing until it is enabled, then the first page for the document and the kind', async () => {
    listDocumentHistory.mockResolvedValue(page([entry('h1', '2026-10-20T09:00:00Z')]));
    const { result, rerender } = renderHook(({ enabled }) => useDocumentHistory('in/a.pdf', 'FIELD_EDITS', enabled), {
      initialProps: { enabled: false },
    });
    expect(listDocumentHistory).not.toHaveBeenCalled();
    // Not read yet is loading, never an empty history.
    expect(result.current.loading).toBe(true);
    rerender({ enabled: true });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(listDocumentHistory).toHaveBeenCalledWith({ objectKey: 'in/a.pdf', kind: 'FIELD_EDITS', nextToken: null });
    expect(result.current.entries.map((e) => e.id)).toEqual(['h1']);
    expect(result.current.hasMore).toBe(false);
  });

  it('reads on by itself over empty filtered pages, at most three more, then leaves the rest to Load more', async () => {
    listDocumentHistory
      .mockResolvedValueOnce(page([], 't1'))
      .mockResolvedValueOnce(page([], 't2'))
      .mockResolvedValueOnce(page([], 't3'))
      .mockResolvedValueOnce(page([], 't4'))
      .mockResolvedValueOnce(page([entry('h9', '2026-10-01T09:00:00Z')]));
    const { result } = renderHook(() => useDocumentHistory('in/a.pdf', 'REVIEW_RESULTS'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(MAX_AUTO_CONTINUES).toBe(3);
    expect(tokensRead()).toEqual([null, 't1', 't2', 't3']);
    expect(result.current.entries).toEqual([]);
    expect(result.current.hasMore).toBe(true);
    await act(async () => {
      await result.current.loadMore();
    });
    expect(tokensRead()).toEqual([null, 't1', 't2', 't3', 't4']);
    expect(result.current.entries.map((e) => e.id)).toEqual(['h9']);
    expect(result.current.hasMore).toBe(false);
  });

  it('stops reading on by itself at the first page that kept an entry', async () => {
    listDocumentHistory.mockResolvedValueOnce(page([], 't1')).mockResolvedValueOnce(page([entry('h1', '2026-10-20T09:00:00Z')], 't2'));
    const { result } = renderHook(() => useDocumentHistory('in/a.pdf', 'ALL'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(tokensRead()).toEqual([null, 't1']);
    expect(result.current.hasMore).toBe(true);
  });

  it('appends the next page and keeps the rows sorted newest first, the earlier records included', async () => {
    listDocumentHistory
      .mockResolvedValueOnce(page([entry('h2', '2026-10-21T09:00:00Z'), entry('h1', '2026-10-20T09:00:00Z')], 't1'))
      // The earlier review records come after the history, and may be newer than its last entry.
      .mockResolvedValueOnce(page([entry('l1', '2026-10-20T12:00:00Z', { legacy: true, source: 'legacy' })]));
    const { result } = renderHook(() => useDocumentHistory('in/a.pdf', 'ALL'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.entries.map((e) => e.id)).toEqual(['h2', 'l1', 'h1']);
  });

  it('keeps the rows when the page token is refused, and restarts from the first page', async () => {
    listDocumentHistory
      .mockResolvedValueOnce(page([entry('h1', '2026-10-20T09:00:00Z')], 't1'))
      .mockRejectedValueOnce({ errors: [{ message: 'BAD_CURSOR: the page token is not valid for this list', errorType: 'BadRequest' }] })
      .mockResolvedValueOnce(page([entry('h3', '2026-10-22T09:00:00Z')]));
    const { result } = renderHook(() => useDocumentHistory('in/a.pdf', 'ALL'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => {
      await result.current.loadMore();
    });
    expect(result.current.tokenRefused).toBe(true);
    expect(result.current.hasMore).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.entries.map((e) => e.id)).toEqual(['h1']);
    await act(async () => {
      await result.current.restart();
    });
    expect(tokensRead()).toEqual([null, 't1', null]);
    expect(result.current.tokenRefused).toBe(false);
    expect(result.current.entries.map((e) => e.id)).toEqual(['h3']);
  });

  it('reports a failed read as an error, not as an empty history', async () => {
    const failure = new Error('offline');
    listDocumentHistory.mockRejectedValue(failure);
    const { result } = renderHook(() => useDocumentHistory('in/a.pdf', 'ALL'));
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBe(failure);
    expect(result.current.entries).toEqual([]);
  });

  it('drops a reply for a document it no longer shows', async () => {
    let answer: (value: unknown) => void = () => undefined;
    listDocumentHistory
      .mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)))
      .mockResolvedValueOnce(page([entry('b1', '2026-10-20T09:00:00Z')]));
    const { result, rerender } = renderHook(({ key }) => useDocumentHistory(key, 'ALL'), { initialProps: { key: 'in/a.pdf' } });
    rerender({ key: 'in/b.pdf' });
    await waitFor(() => expect(result.current.entries.map((e) => e.id)).toEqual(['b1']));
    await act(async () => answer(page([entry('a1', '2026-10-21T09:00:00Z')])));
    expect(result.current.entries.map((e) => e.id)).toEqual(['b1']);
  });
});
