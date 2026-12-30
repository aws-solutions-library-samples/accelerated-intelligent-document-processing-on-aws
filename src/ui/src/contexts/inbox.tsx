// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The one Inbox poll for the whole app. Mounted once in the authenticated shell
// (AuthRoutes), so the bell, the navigation badge and the Inbox page share a single
// 60-second `listInboxMessages` request instead of each polling on its own.
//
// Arriving messages never raise a flash message: the bell badge and the navigation
// badge are the only signal. Flash messages are reserved for the user's own actions.
import React, { createContext, useCallback, useMemo, useRef, useState } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import { generateClient } from '../api/client-shim';
import {
  clearReadInboxMessages as clearReadInboxMessagesMutation,
  deleteInboxMessages as deleteInboxMessagesMutation,
  listInboxMessages as listInboxMessagesQuery,
  markAllInboxMessagesRead as markAllInboxMessagesReadMutation,
  markInboxMessages as markInboxMessagesMutation,
} from '../graphql/generated';
import type { InboxMessage, InboxMutationResult } from '../graphql/generated/operation-types';
import { localizeInboxMessage } from '../components/inbox/server-messages';
import useAppContext from './app';
import usePolling from '../hooks/use-polling';
import { describeApiError, raisedErrorMessages, UiError } from '../hooks/utils/graphql-error';

const client = generateClient();
const logger = new ConsoleLogger('InboxProvider');

export const INBOX_POLL_INTERVAL_MS = 60_000;
export const BELL_RECENT_LIMIT = 5;
export type InboxSeverity = 'info' | 'success' | 'warning' | 'error';
export interface InboxMutationOptions {
  silent?: boolean;
}
export interface InboxContextValue {
  /** null until the first successful load. */
  unreadCount: number | null;
  /** Newest BELL_RECENT_LIMIT messages, read and unread. */
  recent: readonly InboxMessage[];
  loaded: boolean;
  pollError: unknown;
  /** Bumped when the newest id or unreadCount changes between polls, and after own mutations. */
  changeToken: number;
  /** Waits for an in-flight poll, then polls again. */
  refresh: () => Promise<void>;
  /**
   * Call before a list read that reports the unread count. The returned function
   * applies that count and returns true, or applies nothing and returns false when
   * one of the user's own mark, delete or clear actions started since: the read is
   * then stale and would put the old count back on the bell and navigation badges.
   */
  beginUnreadSync: () => (n: number | null) => boolean;
  markMessages: (msgs: readonly InboxMessage[], read: boolean, o?: InboxMutationOptions) => Promise<InboxMutationResult>;
  markAllRead: (o?: InboxMutationOptions) => Promise<InboxMutationResult>;
  deleteMessages: (msgs: readonly InboxMessage[]) => Promise<InboxMutationResult>;
  clearRead: () => Promise<InboxMutationResult>;
}

export const InboxContext = createContext<InboxContextValue | null>(null);

interface InboxState {
  unreadCount: number | null;
  recent: readonly InboxMessage[];
  loaded: boolean;
  pollError: unknown;
  changeToken: number;
}

interface Snapshot {
  unreadCount: number | null;
  recent: readonly InboxMessage[];
}

const INITIAL_STATE: InboxState = { unreadCount: null, recent: [], loaded: false, pollError: null, changeToken: 0 };

/**
 * The notices shown after the user's own Inbox actions, worded when the action succeeds, and
 * the phrase naming each action in its error, worded when the action fails.
 */
const messages = defineMessages<{
  markedRead: { readonly count: number };
  markedUnread: { readonly count: number };
  markedAllRead: NoMessageValues;
  deleted: { readonly count: number };
  clearedRead: NoMessageValues;
  markReadAction: NoMessageValues;
  markUnreadAction: NoMessageValues;
  markAllReadAction: NoMessageValues;
  deleteMessagesAction: NoMessageValues;
  clearReadAction: NoMessageValues;
}>({
  markedRead: {
    id: 'inbox.provider.markedRead',
    defaultMessage: 'Marked {count, plural, one {# message} other {# messages}} as read',
    description: 'Notice at the top of the page after the user marked Inbox messages as read. {count} is the number of messages marked.',
  },
  markedUnread: {
    id: 'inbox.provider.markedUnread',
    defaultMessage: 'Marked {count, plural, one {# message} other {# messages}} as unread',
    description: 'Notice at the top of the page after the user marked Inbox messages as unread. {count} is the number of messages marked.',
  },
  markedAllRead: {
    id: 'inbox.provider.markedAllRead',
    defaultMessage: 'Marked all messages as read',
    description: 'Notice at the top of the page after the user marked every Inbox message as read.',
  },
  deleted: {
    id: 'inbox.provider.deleted',
    defaultMessage: 'Deleted {count, plural, one {# message} other {# messages}}',
    description: 'Notice at the top of the page after the user deleted Inbox messages. {count} is the number of messages deleted.',
  },
  clearedRead: {
    id: 'inbox.provider.clearedRead',
    defaultMessage: 'Cleared read messages',
    description: 'Notice at the top of the page after the user deleted every Inbox message they had read.',
  },
  markReadAction: {
    id: 'inbox.provider.markReadAction',
    defaultMessage: 'mark messages as read',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Inbox messages cannot be marked as read.',
  },
  markUnreadAction: {
    id: 'inbox.provider.markUnreadAction',
    defaultMessage: 'mark messages as unread',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Inbox messages cannot be marked as unread.',
  },
  markAllReadAction: {
    id: 'inbox.provider.markAllReadAction',
    defaultMessage: 'mark all messages as read',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when marking every Inbox message as read fails.',
  },
  deleteMessagesAction: {
    id: 'inbox.provider.deleteMessagesAction',
    defaultMessage: 'delete messages',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Inbox messages cannot be deleted.',
  },
  clearReadAction: {
    id: 'inbox.provider.clearReadAction',
    defaultMessage: 'clear read messages',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when deleting every Inbox message already read fails.',
  },
});

// The API returns null only when the resolver failed without an error envelope.
const requireResult = (value: InboxMutationResult | null | undefined, field: string): InboxMutationResult => {
  if (value == null) throw new UiError(raisedErrorMessages.noResult, { operation: field });
  return value;
};

const unreadAmong = (msgs: readonly InboxMessage[]): number => msgs.filter((m) => !m.read).length;

interface InboxProviderProps {
  children: React.ReactNode;
  /** Only Annotators have an Inbox; for everyone else nothing is fetched. */
  enabled?: boolean;
}

export const InboxProvider = ({ children, enabled = true }: InboxProviderProps): React.JSX.Element => {
  // The mutations below word their notices with it, and `recent` its server messages: the
  // poll, refresh and the unread sync never read it, so a language switch sends no request.
  const intl = useIntl();
  const { setSuccessMessage, setErrorMessage } = useAppContext();
  const [state, setState] = useState<InboxState>(INITIAL_STATE);

  // Latest committed state, read by the poll and by mutation snapshots.
  const stateRef = useRef<InboxState>(INITIAL_STATE);
  stateRef.current = state;
  // The poll currently on the wire; an overlapping tick reuses it.
  const inFlightRef = useRef<Promise<void> | null>(null);
  // Bumped at the start and end of every mutation; a poll whose snapshot is stale is discarded.
  const mutationEpochRef = useRef(0);

  const poll = useCallback((): Promise<void> => {
    if (inFlightRef.current) return inFlightRef.current;
    const epoch = mutationEpochRef.current;
    const request = (async () => {
      try {
        const result = await client.graphql({ query: listInboxMessagesQuery, variables: { limit: BELL_RECENT_LIMIT } });
        if (epoch !== mutationEpochRef.current) return;
        const page = result.data?.listInboxMessages;
        const items: readonly InboxMessage[] = page?.items ?? [];
        const count = page?.unreadCount ?? 0;
        setState((prev) => {
          const changed = prev.loaded && (prev.unreadCount !== count || prev.recent[0]?.id !== items[0]?.id);
          return {
            unreadCount: count,
            recent: items,
            loaded: true,
            pollError: null,
            changeToken: changed ? prev.changeToken + 1 : prev.changeToken,
          };
        });
      } catch (err) {
        logger.error('listInboxMessages poll failed', err);
        if (epoch !== mutationEpochRef.current) return;
        setState((prev) => ({ ...prev, pollError: err }));
      } finally {
        inFlightRef.current = null;
      }
    })();
    inFlightRef.current = request;
    return request;
  }, []);

  usePolling(poll, { enabled, intervalMs: INBOX_POLL_INTERVAL_MS, immediate: true });

  const refresh = useCallback(async (): Promise<void> => {
    if (inFlightRef.current) await inFlightRef.current;
    await poll();
  }, [poll]);

  const beginUnreadSync = useCallback((): ((n: number | null) => boolean) => {
    const epoch = mutationEpochRef.current;
    return (n: number | null): boolean => {
      if (epoch !== mutationEpochRef.current) return false;
      if (n != null) setState((prev) => (prev.unreadCount === n ? prev : { ...prev, unreadCount: n }));
      return true;
    };
  }, []);

  const runMutation = useCallback(
    async (
      optimistic: (s: Snapshot) => Snapshot,
      call: () => Promise<InboxMutationResult>,
      action: TypedMessageDescriptor<NoMessageValues>,
      successText: (r: InboxMutationResult) => string,
      silent: boolean,
    ): Promise<InboxMutationResult> => {
      mutationEpochRef.current += 1;
      const snapshot: Snapshot = { unreadCount: stateRef.current.unreadCount, recent: stateRef.current.recent };
      setState((prev) => ({ ...prev, ...optimistic({ unreadCount: prev.unreadCount, recent: prev.recent }) }));
      try {
        const result = await call();
        mutationEpochRef.current += 1;
        setState((prev) => ({ ...prev, unreadCount: result.unreadCount, changeToken: prev.changeToken + 1 }));
        void refresh();
        if (!silent) setSuccessMessage(successText(result));
        return result;
      } catch (err) {
        mutationEpochRef.current += 1;
        logger.error(`Inbox mutation failed: ${String(action.defaultMessage)}`, err);
        setState((prev) => ({ ...prev, unreadCount: snapshot.unreadCount, recent: snapshot.recent }));
        setErrorMessage(describeApiError(err, action, intl));
        throw err;
      }
    },
    [refresh, setErrorMessage, setSuccessMessage, intl],
  );

  const markMessages = useCallback(
    (msgs: readonly InboxMessage[], read: boolean, o?: InboxMutationOptions): Promise<InboxMutationResult> => {
      const ids = msgs.map((m) => m.id);
      const idSet = new Set(ids);
      const delta = msgs.filter((m) => m.read !== read).length;
      const readAt = read ? new Date().toISOString() : null;
      return runMutation(
        (s) => ({
          unreadCount: s.unreadCount == null ? null : Math.max(0, s.unreadCount + (read ? -delta : delta)),
          recent: s.recent.map((m) => (idSet.has(m.id) ? { ...m, read, readAt } : m)),
        }),
        async () => {
          const res = await client.graphql({ query: markInboxMessagesMutation, variables: { ids, read } });
          return requireResult(res.data?.markInboxMessages, 'markInboxMessages');
        },
        read ? messages.markReadAction : messages.markUnreadAction,
        (r) => intl.formatMessage(read ? messages.markedRead : messages.markedUnread, { count: r.updated }),
        o?.silent ?? false,
      );
    },
    [runMutation, intl],
  );

  const markAllRead = useCallback(
    (o?: InboxMutationOptions): Promise<InboxMutationResult> => {
      const readAt = new Date().toISOString();
      return runMutation(
        (s) => ({
          unreadCount: s.unreadCount == null ? null : 0,
          recent: s.recent.map((m) => (m.read ? m : { ...m, read: true, readAt })),
        }),
        async () => {
          const res = await client.graphql({ query: markAllInboxMessagesReadMutation });
          return requireResult(res.data?.markAllInboxMessagesRead, 'markAllInboxMessagesRead');
        },
        messages.markAllReadAction,
        () => intl.formatMessage(messages.markedAllRead),
        o?.silent ?? false,
      );
    },
    [runMutation, intl],
  );

  const deleteMessages = useCallback(
    (msgs: readonly InboxMessage[]): Promise<InboxMutationResult> => {
      const ids = msgs.map((m) => m.id);
      const idSet = new Set(ids);
      const unread = unreadAmong(msgs);
      return runMutation(
        (s) => ({
          unreadCount: s.unreadCount == null ? null : Math.max(0, s.unreadCount - unread),
          recent: s.recent.filter((m) => !idSet.has(m.id)),
        }),
        async () => {
          const res = await client.graphql({ query: deleteInboxMessagesMutation, variables: { ids } });
          return requireResult(res.data?.deleteInboxMessages, 'deleteInboxMessages');
        },
        messages.deleteMessagesAction,
        (r) => intl.formatMessage(messages.deleted, { count: r.updated }),
        false,
      );
    },
    [runMutation, intl],
  );

  const clearRead = useCallback(
    (): Promise<InboxMutationResult> =>
      runMutation(
        (s) => ({ unreadCount: s.unreadCount, recent: s.recent.filter((m) => !m.read) }),
        async () => {
          const res = await client.graphql({ query: clearReadInboxMessagesMutation });
          return requireResult(res.data?.clearReadInboxMessages, 'clearReadInboxMessages');
        },
        messages.clearReadAction,
        () => intl.formatMessage(messages.clearedRead),
        false,
      ),
    [runMutation, intl],
  );

  // Server messages in the reader's language (server-messages.ts), worded again when the
  // language changes, with no request.
  const recent = useMemo(() => state.recent.map((m) => localizeInboxMessage(m, intl)), [state.recent, intl]);

  const value = useMemo<InboxContextValue>(
    () => ({
      unreadCount: state.unreadCount,
      recent,
      loaded: state.loaded,
      pollError: state.pollError,
      changeToken: state.changeToken,
      refresh,
      beginUnreadSync,
      markMessages,
      markAllRead,
      deleteMessages,
      clearRead,
    }),
    [state, recent, refresh, beginUnreadSync, markMessages, markAllRead, deleteMessages, clearRead],
  );

  return <InboxContext.Provider value={value}>{children}</InboxContext.Provider>;
};

export default InboxProvider;
