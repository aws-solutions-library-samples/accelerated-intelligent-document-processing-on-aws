// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCallback, useContext, useMemo, useRef, useState } from 'react';
import { createIntl, defineMessages, IntlContext, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../api/client-shim';
import {
  listConfigProfileRevisions,
  getConfigProfileRevision,
  restoreConfigProfileRevision,
  labelConfigProfileRevision,
  deleteConfigProfileRevision,
} from '../graphql/generated';
import { describeServerText } from './utils/graphql-error';

const logger = new ConsoleLogger('useConfigProfileRevisions');
const client = generateClient();

// The text shown when the server sends no reason.
const messages = defineMessages<{
  loadHistoryFailed: NoMessageValues;
  loadFailed: { readonly revision: string };
  restoreFailed: { readonly revision: string };
  updateFailed: { readonly revision: string };
  deleteFailed: { readonly revision: string };
}>({
  loadHistoryFailed: {
    id: 'configuration.revisions.loadHistoryFailed',
    defaultMessage: 'Failed to load revision history',
    description:
      "Error on the Configuration page's revision history of a profile when the list of revisions could not be loaded and the server gave no reason.",
  },
  loadFailed: {
    id: 'configuration.revisions.loadFailed',
    defaultMessage: 'Failed to load r{revision}',
    description:
      'Error in the revision history when the configuration saved in one revision could not be loaded and the server gave no reason. {revision} is the revision number, written as digits without separators, such as 3; the letter r before it is part of the message.',
  },
  restoreFailed: {
    id: 'configuration.revisions.restoreFailed',
    defaultMessage: 'Failed to restore r{revision}',
    description:
      'Error in the revision history when restoring a revision failed and the server gave no reason. {revision} is the revision number, written as digits without separators, such as 3; the letter r before it is part of the message.',
  },
  updateFailed: {
    id: 'configuration.revisions.updateFailed',
    defaultMessage: 'Failed to update r{revision}',
    description:
      "Error in the revision history when saving a revision's label or notes failed and the server gave no reason. {revision} is the revision number, written as digits without separators, such as 3; the letter r before it is part of the message.",
  },
  deleteFailed: {
    id: 'configuration.revisions.deleteFailed',
    defaultMessage: 'Failed to delete r{revision}',
    description:
      'Error in the revision history when deleting a revision failed and the server gave no reason. {revision} is the revision number, written as digits without separators, such as 3; the letter r before it is part of the message.',
  },
});

/** Without an `IntlProvider` (a bare hook test) the text is the English. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });
// The number goes in as text, so no locale adds a thousands separator to it (r1000, not r1 000).
const revisionLabel = (revision: number): string => String(revision);

/**
 * One immutable snapshot of a Configuration Profile's configuration, cut on
 * every save.
 */
export interface ConfigProfileRevision {
  revision: number;
  createdAt?: string | null;
  createdBy?: string | null;
  label?: string | null;
  notes?: string | null;
  sizeBytes?: number | null;
  classFingerprint?: string | null;
  /** Pinned by a test run; exempt from retention pruning. */
  pinned?: boolean | null;
  /** The revision the profile's current configuration reflects. */
  published?: boolean | null;
}

/**
 * What the hook has to say about a failure: the server's own text, shown as it is, or one of
 * the messages above with its revision. Kept unformatted in state and worded where `error` is
 * read, so the text follows a language switch and a switch changes no callback (and so starts
 * no request).
 */
type Failure = string | { readonly message: MessageDescriptor; readonly revision?: number };

/** Server errors are surfaced verbatim: scope denials must not look like bugs. */
const errorMessage = (error: { type?: string | null; message?: string | null } | null | undefined, fallback: Failure): Failure =>
  error?.message || fallback;

const useConfigProfileRevisions = () => {
  const intl: IntlShape = (useContext(IntlContext) as IntlShape | null) ?? englishIntl;
  const [revisions, setRevisions] = useState<ConfigProfileRevision[]>([]);
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);
  const error = useMemo((): string | null => {
    if (failure === null) return null;
    if (typeof failure === 'string') return describeServerText(failure, intl);
    return failure.revision === undefined
      ? intl.formatMessage(failure.message)
      : intl.formatMessage(failure.message, { revision: revisionLabel(failure.revision) });
  }, [failure, intl]);
  /** Sets or clears the error a caller shows (callers clear it when the alert is dismissed). */
  const setError = useCallback((text: string | null) => setFailure(text), []);
  /**
   * False when the profile's configuration was changed without recording a
   * revision: new documents then run the published revision, not what the
   * editor shows. Null when there is nothing to compare.
   */
  const [profileMatchesPublished, setProfileMatchesPublished] = useState<boolean | null>(null);

  // Only the newest request may set state: switching profiles quickly can
  // resolve an older request last, and its verdict would then be shown under the
  // newer profile's name.
  const latestRequest = useRef(0);

  const loadRevisions = useCallback(async (profileName: string) => {
    if (!profileName) return;
    latestRequest.current += 1;
    const request = latestRequest.current;
    const isStale = () => request !== latestRequest.current;
    setLoading(true);
    setFailure(null);
    setProfileMatchesPublished(null);
    try {
      const result = await client.graphql({ query: listConfigProfileRevisions, variables: { profileName } });
      if (isStale()) return;
      const response = result.data.listConfigProfileRevisions;
      if (!response?.success) {
        setFailure(errorMessage(response?.error, { message: messages.loadHistoryFailed }));
        setRevisions([]);
        setProfileMatchesPublished(null);
        return;
      }
      setRevisions((response.revisions ?? []).filter(Boolean) as ConfigProfileRevision[]);
      setProfileMatchesPublished(response.profileMatchesPublished ?? null);
    } catch (err) {
      if (isStale()) return;
      logger.error('Error loading configuration profile revisions', err);
      setFailure({ message: messages.loadHistoryFailed });
      setRevisions([]);
      setProfileMatchesPublished(null);
    } finally {
      if (!isStale()) setLoading(false);
    }
  }, []);

  /** Full configuration recorded in one revision, or null when unavailable. */
  const fetchRevisionConfig = useCallback(async (profileName: string, revision: number): Promise<Record<string, unknown> | null> => {
    try {
      const result = await client.graphql({ query: getConfigProfileRevision, variables: { profileName, revision } });
      const response = result.data.getConfigProfileRevision;
      if (!response?.success || !response.config) {
        setFailure(errorMessage(response?.error, { message: messages.loadFailed, revision }));
        return null;
      }
      return JSON.parse(response.config) as Record<string, unknown>;
    } catch (err) {
      logger.error('Error loading revision configuration', err);
      setFailure({ message: messages.loadFailed, revision });
      return null;
    }
  }, []);

  const restoreRevision = useCallback(
    async (profileName: string, revision: number): Promise<number | null> => {
      setFailure(null);
      try {
        const result = await client.graphql({ query: restoreConfigProfileRevision, variables: { profileName, revision } });
        const response = result.data.restoreConfigProfileRevision;
        if (!response?.success) {
          setFailure(errorMessage(response?.error, { message: messages.restoreFailed, revision }));
          return null;
        }
        await loadRevisions(profileName);
        return response.revision ?? null;
      } catch (err) {
        logger.error('Error restoring revision', err);
        setFailure({ message: messages.restoreFailed, revision });
        return null;
      }
    },
    [loadRevisions],
  );

  const labelRevision = useCallback(
    async (profileName: string, revision: number, label: string, notes: string): Promise<boolean> => {
      setFailure(null);
      try {
        const result = await client.graphql({
          query: labelConfigProfileRevision,
          variables: { profileName, revision, label, notes },
        });
        const response = result.data.labelConfigProfileRevision;
        if (!response?.success) {
          setFailure(errorMessage(response?.error, { message: messages.updateFailed, revision }));
          return false;
        }
        await loadRevisions(profileName);
        return true;
      } catch (err) {
        logger.error('Error labeling revision', err);
        setFailure({ message: messages.updateFailed, revision });
        return false;
      }
    },
    [loadRevisions],
  );

  const deleteRevision = useCallback(
    async (profileName: string, revision: number): Promise<boolean> => {
      setFailure(null);
      try {
        const result = await client.graphql({ query: deleteConfigProfileRevision, variables: { profileName, revision } });
        const response = result.data.deleteConfigProfileRevision;
        if (!response?.success) {
          setFailure(errorMessage(response?.error, { message: messages.deleteFailed, revision }));
          return false;
        }
        await loadRevisions(profileName);
        return true;
      } catch (err) {
        logger.error('Error deleting revision', err);
        setFailure({ message: messages.deleteFailed, revision });
        return false;
      }
    },
    [loadRevisions],
  );

  return {
    revisions,
    profileMatchesPublished,
    loading,
    error,
    setError,
    loadRevisions,
    fetchRevisionConfig,
    restoreRevision,
    labelRevision,
    deleteRevision,
  };
};

export default useConfigProfileRevisions;
