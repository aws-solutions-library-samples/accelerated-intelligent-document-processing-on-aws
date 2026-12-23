// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// One list of a document's history (all entries, its field edits, or its review results),
// loaded a page at a time. The server filters a kind after reading a page, so a page may
// come back empty with more to read: the hook then reads on by itself, up to
// MAX_AUTO_CONTINUES more pages, before it leaves the rest to Load more. A refused page
// token (BAD_CURSOR) keeps the rows shown and says so, offering to load from the start.
import { useCallback, useEffect, useRef, useState } from 'react';

import { isRefusedPageToken } from '../../hooks/utils/graphql-error';
import { listDocumentHistory } from './history-api';
import type { DocumentHistoryEntry, DocumentHistoryKind } from './history-api';

/** How many more pages are read by themselves after a page that kept no entry. */
export const MAX_AUTO_CONTINUES = 3;

export interface DocumentHistoryList {
  entries: DocumentHistoryEntry[];
  /** The first page is loading. */
  loading: boolean;
  loadingMore: boolean;
  /** Why the last read failed (not a refused token); the rows already shown stay. */
  error: unknown;
  /** There is more to read. */
  hasMore: boolean;
  /** The server refused the token for the next page. */
  tokenRefused: boolean;
  restarting: boolean;
  loadMore: () => Promise<void>;
  /** Clear the list and load its first page again. */
  restart: () => Promise<void>;
}

const instant = (entry: DocumentHistoryEntry): number => {
  const ms = Date.parse(entry.at);
  return Number.isNaN(ms) ? 0 : ms;
};

/** Newest first. Entries from the earlier records come after the history's, so the loaded rows are sorted by time. */
const newestFirst = (entries: DocumentHistoryEntry[]): DocumentHistoryEntry[] => [...entries].sort((a, b) => instant(b) - instant(a));

/** `enabled` false: nothing is read (a tab not opened yet). */
export const useDocumentHistory = (objectKey: string, kind: DocumentHistoryKind, enabled = true): DocumentHistoryList => {
  const [entries, setEntries] = useState<DocumentHistoryEntry[]>([]);
  const [nextToken, setNextToken] = useState<string | null>(null);
  // Loading until the first page is read, so an unread list never shows as empty.
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [tokenRefused, setTokenRefused] = useState(false);
  const [restarting, setRestarting] = useState(false);
  // Each first read gets a number; a reply to an older one is dropped.
  const generation = useRef(0);

  /** A page, then up to MAX_AUTO_CONTINUES more while each kept no entry. */
  const readFrom = useCallback(
    async (token: string | null): Promise<{ entries: DocumentHistoryEntry[]; nextToken: string | null }> => {
      let page = await listDocumentHistory({ objectKey, kind, nextToken: token });
      const read = [...page.entries];
      for (let more = 0; read.length === 0 && page.nextToken && more < MAX_AUTO_CONTINUES; more += 1) {
        page = await listDocumentHistory({ objectKey, kind, nextToken: page.nextToken });
        read.push(...page.entries);
      }
      return { entries: read, nextToken: page.nextToken ?? null };
    },
    [objectKey, kind],
  );

  const loadFirst = useCallback(async () => {
    generation.current += 1;
    const mine = generation.current;
    setLoading(true);
    try {
      const page = await readFrom(null);
      if (mine !== generation.current) return;
      setEntries(newestFirst(page.entries));
      setNextToken(page.nextToken);
      setTokenRefused(false);
      setError(null);
    } catch (err) {
      if (mine !== generation.current) return;
      setError(err);
    } finally {
      if (mine === generation.current) setLoading(false);
    }
  }, [readFrom]);

  useEffect(() => {
    if (!enabled || !objectKey) return undefined;
    void loadFirst();
    return () => {
      // A reply after the key, the kind or the page changed is not this list's.
      generation.current += 1;
    };
  }, [enabled, objectKey, loadFirst]);

  const loadMore = useCallback(async () => {
    if (!nextToken) return;
    const mine = generation.current;
    setLoadingMore(true);
    try {
      const page = await readFrom(nextToken);
      if (mine !== generation.current) return;
      setEntries((prev) => newestFirst([...prev, ...page.entries]));
      setNextToken(page.nextToken);
    } catch (err) {
      if (mine !== generation.current) return;
      if (isRefusedPageToken(err)) {
        setTokenRefused(true);
        setNextToken(null);
      } else {
        setError(err);
      }
    } finally {
      if (mine === generation.current) setLoadingMore(false);
    }
  }, [nextToken, readFrom]);

  const restart = useCallback(async () => {
    setRestarting(true);
    try {
      await loadFirst();
    } finally {
      setRestarting(false);
    }
  }, [loadFirst]);

  return { entries, loading, loadingMore, error, hasMore: !!nextToken, tokenRefused, restarting, loadMore, restart };
};
