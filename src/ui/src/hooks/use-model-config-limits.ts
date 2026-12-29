// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState, useEffect } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import {
  getModelConfigLimits,
  updateModelConfigLimits as updateModelConfigLimitsOp,
  restoreDefaultModelConfigLimits as restoreDefaultModelConfigLimitsOp,
} from '../graphql/generated';
import { parseModelConfigLimitsData } from '../graphql/awsjson-parsers';
import { describeServerText } from './utils/graphql-error';
import { getErrorMessage } from '../utils/errorUtils';
import type { ModelConfigLimitsData } from '../graphql/awsjson-types';

interface UseModelConfigLimitsReturn {
  modelConfigLimits: ModelConfigLimitsData | null;
  defaultModelConfigLimits: ModelConfigLimitsData | null;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  fetchModelConfigLimits: (silent?: boolean) => Promise<void>;
  updateModelConfigLimits: (newLimits: unknown) => Promise<boolean>;
  restoreDefaultModelConfigLimits: () => Promise<boolean>;
}

const client = generateClient();
const logger = new ConsoleLogger('useModelConfigLimits');

const messages = defineMessages<{
  loadFailed: { readonly error: string };
  updateFailed: { readonly error: string };
  restoreFailed: { readonly error: string };
  loadFallback: NoMessageValues;
  updateFallback: NoMessageValues;
  restoreFallback: NoMessageValues;
  parseFailed: NoMessageValues;
}>({
  loadFailed: {
    id: 'modelConfigLimits.hook.loadFailed',
    defaultMessage: 'Failed to load model config limits: {error}',
    description:
      'Error shown on the Model Limits page when the limits could not be loaded. {error} is the reason, from the server or one of the other messages here, for example "Failed to parse model config limits from server response".',
  },
  updateFailed: {
    id: 'modelConfigLimits.hook.updateFailed',
    defaultMessage: 'Failed to update model config limits: {error}',
    description:
      'Error shown on the Model Limits page when saving the limits failed. {error} is the reason, usually text sent by the server.',
  },
  restoreFailed: {
    id: 'modelConfigLimits.hook.restoreFailed',
    defaultMessage: 'Failed to restore default model config limits: {error}',
    description:
      'Error shown on the Model Limits page when restoring the default limits failed. {error} is the reason, usually text sent by the server.',
  },
  loadFallback: {
    id: 'modelConfigLimits.hook.loadFallback',
    defaultMessage: 'Failed to load model config limits',
    description: 'The reason given in the "could not load" error when the server answered without a reason.',
  },
  updateFallback: {
    id: 'modelConfigLimits.hook.updateFallback',
    defaultMessage: 'Failed to update model config limits',
    description: 'The reason given in the "could not save" error when the server answered without a reason.',
  },
  restoreFallback: {
    id: 'modelConfigLimits.hook.restoreFallback',
    defaultMessage: 'Failed to restore default model config limits',
    description: 'The reason given in the "could not restore" error when the server answered without a reason.',
  },
  parseFailed: {
    id: 'modelConfigLimits.hook.parseFailed',
    defaultMessage: 'Failed to parse model config limits from server response',
    description: 'The reason given in the "could not load" error when the limits the server sent could not be read.',
  },
});

// Log text of a failure the server gave no reason for; the page shows its own sentence instead.
const NO_SERVER_REASON = 'no usable reason from the server';

type FailedAction = 'load' | 'update' | 'restore';

/**
 * What went wrong, kept as data and turned into text while the hook renders: a callback created
 * at mount holds the English `intl` of the first render, before the catalog loads.
 * `detail` is the server's own text, shown as it came.
 */
interface LimitsFailure {
  action: FailedAction;
  detail: string;
  detailIsServerText: boolean;
  /**
   * What a call threw, when it threw: an `Error`, a `UiError` or the client's `{ errors: [...] }` object,
   * worded at render by PR 1's `getErrorMessage` (as text, the object read « [object Object] »).
   */
  cause?: unknown;
}

class LimitsFailureError extends Error {
  constructor(
    readonly reason: string,
    readonly isServerText: boolean,
  ) {
    super(isServerText ? reason : [NO_SERVER_REASON, reason].join(': '));
  }
}

const FAILED_MESSAGE = { load: messages.loadFailed, update: messages.updateFailed, restore: messages.restoreFailed } as const;
const FALLBACK_MESSAGE = { load: messages.loadFallback, update: messages.updateFallback, restore: messages.restoreFallback } as const;

const formatFailure = (intl: IntlShape, failure: LimitsFailure): string => {
  let error = failure.cause === undefined ? describeServerText(failure.detail, intl) : getErrorMessage(failure.cause, intl);
  if (!failure.detailIsServerText) {
    error = intl.formatMessage(failure.detail === 'parse' ? messages.parseFailed : FALLBACK_MESSAGE[failure.action]);
  }
  return intl.formatMessage(FAILED_MESSAGE[failure.action], { error });
};

/** A server reason is text to show as sent; an absent one stands for the action's own fallback sentence. */
const serverReason = (text: string | null | undefined): LimitsFailureError =>
  text ? new LimitsFailureError(text, true) : new LimitsFailureError('fallback', false);

const toFailure = (action: FailedAction, err: unknown): LimitsFailure => {
  if (err instanceof LimitsFailureError) return { action, detail: err.reason, detailIsServerText: err.isServerText };
  return { action, detail: '', detailIsServerText: true, cause: err };
};

const useModelConfigLimits = (): UseModelConfigLimitsReturn => {
  const [modelConfigLimits, setModelConfigLimits] = useState<ModelConfigLimitsData | null>(null);
  const [defaultModelConfigLimits, setDefaultModelConfigLimits] = useState<ModelConfigLimitsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const intl = useIntl();
  const [failure, setFailure] = useState<LimitsFailure | null>(null);
  const error = failure ? formatFailure(intl, failure) : null;
  const setError = setFailure;

  const fetchModelConfigLimits = async (silent: boolean = false): Promise<void> => {
    if (silent) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);

    try {
      logger.debug('Fetching model config limits...');
      const result = await client.graphql({ query: getModelConfigLimits });
      logger.debug('API response:', result);

      const response = result.data.getModelConfigLimits;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // modelConfigLimits and defaultModelConfigLimits come as AWSJSON (JSON strings)
      const limitsData = parseModelConfigLimitsData(response.modelConfigLimits as string);
      const defaultLimitsData = parseModelConfigLimitsData(response.defaultModelConfigLimits as string);

      if (limitsData == null || defaultLimitsData == null) {
        throw new LimitsFailureError('parse', false);
      }

      logger.debug('Parsed model config limits:', limitsData);
      logger.debug('Parsed default model config limits:', defaultLimitsData);
      setModelConfigLimits(limitsData);
      setDefaultModelConfigLimits(defaultLimitsData);
    } catch (err: unknown) {
      logger.error('Error fetching model config limits', err);
      setError(toFailure('load', err));
    } finally {
      if (silent) {
        setRefreshing(false);
      } else {
        setLoading(false);
      }
    }
  };

  const updateModelConfigLimits = async (newLimits: unknown): Promise<boolean> => {
    setError(null);
    try {
      logger.debug('Updating model config limits with:', newLimits);

      // Send the entire limits object as AWSJSON (stringify if not already a string)
      const limitsJson = typeof newLimits === 'string' ? newLimits : JSON.stringify(newLimits);

      const result = await client.graphql({
        query: updateModelConfigLimitsOp,
        variables: { modelConfigLimits: limitsJson },
      });

      const response = result.data.updateModelConfigLimits;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // Refetch silently to ensure backend and frontend are in sync
      await fetchModelConfigLimits(true);

      return true;
    } catch (err: unknown) {
      logger.error('Error updating model config limits', err);
      setError(toFailure('update', err));
      return false;
    }
  };

  const restoreDefaultModelConfigLimits = async (): Promise<boolean> => {
    setError(null);
    try {
      logger.debug('Restoring default model config limits...');

      const result = await client.graphql({
        query: restoreDefaultModelConfigLimitsOp,
      });

      const response = result.data.restoreDefaultModelConfigLimits;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // Refetch to get the restored defaults
      await fetchModelConfigLimits(true);

      return true;
    } catch (err: unknown) {
      logger.error('Error restoring default model config limits', err);
      setError(toFailure('restore', err));
      return false;
    }
  };

  useEffect(() => {
    fetchModelConfigLimits();
  }, []);

  return {
    modelConfigLimits,
    defaultModelConfigLimits,
    loading,
    refreshing,
    error,
    fetchModelConfigLimits,
    updateModelConfigLimits,
    restoreDefaultModelConfigLimits,
  };
};

export default useModelConfigLimits;
