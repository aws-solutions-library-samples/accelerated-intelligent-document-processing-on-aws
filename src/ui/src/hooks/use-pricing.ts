// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useState, useEffect } from 'react';
import { generateClient } from '../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { getPricing, updatePricing as updatePricingOp, restoreDefaultPricing as restoreDefaultPricingOp } from '../graphql/generated';
import { parseNonChargeableUnits, parsePricingData } from '../graphql/awsjson-parsers';
import { describeServerText } from './utils/graphql-error';
import { getErrorMessage } from '../utils/errorUtils';
import type { NonChargeableUnits } from '../graphql/awsjson-types';

interface UsePricingReturn {
  pricing: unknown;
  defaultPricing: unknown;
  /**
   * Per pricing key, the metering units `idp_common.metering_units` declares
   * free, as this deployment's resolver reports them.
   *
   * The document cost table needs these to tell a unit that is free from one
   * nobody has priced; it cannot import the declarations and must not guess.
   * `{}` means none reached us — an older resolver, or a fetch that failed — and
   * resolves an omitted unit to unpriced rather than to $0.00. See
   * `components/document-panel/pricing.ts`.
   */
  nonChargeableUnits: NonChargeableUnits;
  loading: boolean;
  refreshing: boolean;
  error: string | null;
  fetchPricing: (silent?: boolean) => Promise<void>;
  updatePricing: (newPricing: unknown) => Promise<boolean>;
  restoreDefaultPricing: () => Promise<boolean>;
}

const client = generateClient();
const logger = new ConsoleLogger('usePricing');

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
    id: 'pricing.hook.loadFailed',
    defaultMessage: 'Failed to load pricing: {error}',
    description:
      'Error shown on the Pricing page (and where pricing is needed) when the prices could not be loaded. {error} is the reason, from the server or one of the other messages here, for example "Failed to parse pricing data from server response".',
  },
  updateFailed: {
    id: 'pricing.hook.updateFailed',
    defaultMessage: 'Failed to update pricing: {error}',
    description: 'Error shown on the Pricing page when saving the prices failed. {error} is the reason, usually text sent by the server.',
  },
  restoreFailed: {
    id: 'pricing.hook.restoreFailed',
    defaultMessage: 'Failed to restore default pricing: {error}',
    description:
      'Error shown on the Pricing page when restoring the default prices failed. {error} is the reason, usually text sent by the server.',
  },
  loadFallback: {
    id: 'pricing.hook.loadFallback',
    defaultMessage: 'Failed to load pricing',
    description: 'The reason given in the "could not load pricing" error when the server answered without a reason.',
  },
  updateFallback: {
    id: 'pricing.hook.updateFallback',
    defaultMessage: 'Failed to update pricing',
    description: 'The reason given in the "could not save pricing" error when the server answered without a reason.',
  },
  restoreFallback: {
    id: 'pricing.hook.restoreFallback',
    defaultMessage: 'Failed to restore default pricing',
    description: 'The reason given in the "could not restore pricing" error when the server answered without a reason.',
  },
  parseFailed: {
    id: 'pricing.hook.parseFailed',
    defaultMessage: 'Failed to parse pricing data from server response',
    description: 'The reason given in the "could not load pricing" error when the prices the server sent could not be read.',
  },
});

// Log text of a failure the server gave no reason for; the page shows its own sentence instead.
const NO_SERVER_REASON = 'no usable reason from the server';

type FailedAction = 'load' | 'update' | 'restore';

/**
 * What went wrong, kept as data and turned into text while the hook renders: a callback created
 * at mount holds the English `intl` of the first render, before the catalog loads.
 * `detail` is the server's own text when `detailIsServerText`, shown as it came.
 */
interface PricingFailure {
  action: FailedAction;
  detail: string;
  detailIsServerText: boolean;
  /**
   * What a call threw, when it threw: an `Error`, a `UiError` or the client's `{ errors: [...] }` object,
   * worded at render by PR 1's `getErrorMessage` (as text, the object read « [object Object] »).
   */
  cause?: unknown;
}

class PricingFailureError extends Error {
  constructor(
    readonly reason: string,
    readonly isServerText: boolean,
  ) {
    super(isServerText ? reason : [NO_SERVER_REASON, reason].join(': '));
  }
}

const FAILED_MESSAGE = { load: messages.loadFailed, update: messages.updateFailed, restore: messages.restoreFailed } as const;
const FALLBACK_MESSAGE = { load: messages.loadFallback, update: messages.updateFallback, restore: messages.restoreFallback } as const;

const formatFailure = (intl: IntlShape, failure: PricingFailure): string => {
  let error = failure.cause === undefined ? describeServerText(failure.detail, intl) : getErrorMessage(failure.cause, intl);
  if (!failure.detailIsServerText) {
    error = intl.formatMessage(failure.detail === 'parse' ? messages.parseFailed : FALLBACK_MESSAGE[failure.action]);
  }
  return intl.formatMessage(FAILED_MESSAGE[failure.action], { error });
};

/** A server reason is text to show as sent; an absent one stands for the action's own fallback sentence. */
const serverReason = (text: string | null | undefined): PricingFailureError =>
  text ? new PricingFailureError(text, true) : new PricingFailureError('fallback', false);

const toFailure = (action: FailedAction, err: unknown): PricingFailure => {
  if (err instanceof PricingFailureError) return { action, detail: err.reason, detailIsServerText: err.isServerText };
  return { action, detail: '', detailIsServerText: true, cause: err };
};

const usePricing = (): UsePricingReturn => {
  const [pricing, setPricing] = useState<unknown>(null);
  const [nonChargeableUnits, setNonChargeableUnits] = useState<NonChargeableUnits>({});
  const [defaultPricing, setDefaultPricing] = useState<unknown>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const intl = useIntl();
  const [failure, setFailure] = useState<PricingFailure | null>(null);
  const error = failure ? formatFailure(intl, failure) : null;
  const setError = setFailure;

  const fetchPricing = async (silent: boolean = false): Promise<void> => {
    if (silent) {
      setRefreshing(true);
    } else {
      setLoading(true);
    }
    setError(null);

    try {
      logger.debug('Fetching pricing...');
      const result = await client.graphql({ query: getPricing });
      logger.debug('API response:', result);

      const response = result.data.getPricing;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // pricing and defaultPricing come as AWSJSON (JSON strings) - parse with typed parser
      const pricingData = parsePricingData(response.pricing as string);
      const defaultPricingData = parsePricingData(response.defaultPricing as string);

      if (pricingData == null || defaultPricingData == null) {
        throw new PricingFailureError('parse', false);
      }

      logger.debug('Parsed pricing:', pricingData);
      logger.debug('Parsed default pricing:', defaultPricingData);
      setPricing(pricingData);
      setDefaultPricing(defaultPricingData);
      setNonChargeableUnits(parseNonChargeableUnits(response.nonChargeableUnits));
    } catch (err: unknown) {
      logger.error('Error fetching pricing', err);
      setError(toFailure('load', err));
    } finally {
      if (silent) {
        setRefreshing(false);
      } else {
        setLoading(false);
      }
    }
  };

  const updatePricing = async (newPricing: unknown): Promise<boolean> => {
    setError(null);
    try {
      logger.debug('Updating pricing with:', newPricing);

      // Send the entire pricing object as AWSJSON (stringify if not already a string)
      const pricingConfig = typeof newPricing === 'string' ? newPricing : JSON.stringify(newPricing);

      logger.debug('Sending pricingConfig:', pricingConfig);

      const result = await client.graphql({
        query: updatePricingOp,
        variables: { pricingConfig },
      });

      const response = result.data.updatePricing;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // Refetch silently to ensure backend and frontend are in sync
      await fetchPricing(true);

      return true;
    } catch (err: unknown) {
      logger.error('Error updating pricing', err);
      setError(toFailure('update', err));
      return false;
    }
  };

  const restoreDefaultPricing = async (): Promise<boolean> => {
    setError(null);
    try {
      logger.debug('Restoring default pricing...');

      const result = await client.graphql({
        query: restoreDefaultPricingOp,
      });

      const response = result.data.restoreDefaultPricing;

      if (!response?.success) {
        throw serverReason(response?.error?.message);
      }

      // Refetch to get the restored defaults
      await fetchPricing(true);

      return true;
    } catch (err: unknown) {
      logger.error('Error restoring default pricing', err);
      setError(toFailure('restore', err));
      return false;
    }
  };

  useEffect(() => {
    fetchPricing();
  }, []);

  return {
    pricing,
    defaultPricing,
    nonChargeableUnits,
    loading,
    refreshing,
    error,
    fetchPricing,
    updatePricing,
    restoreDefaultPricing,
  };
};

export default usePricing;
