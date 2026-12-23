// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { useCallback, useEffect, useRef, useState } from 'react';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../api/client-shim';
import { listIndexedAttributeKeys, lookupDocumentsByAttribute } from '../graphql/generated';
import type { AttributeValue } from './use-config-attribute-mappings';

const logger = new ConsoleLogger('useAttributeLookup');

/** Documents asked for per lookup page: the server's own ceiling. */
export const LOOKUP_PAGE_SIZE = 100;
/**
 * Pages read for one filter before it stops and reports that it was cut short.
 * Bounds what one click can cost; a filter matching more documents than this is
 * better answered by the CLI or SDK, which page without a ceiling.
 */
export const MAX_LOOKUP_PAGES = 10;

/** The documents one attribute filter matched, as the lookup API returned them. */
export interface AttributeLookupResult {
  key: string;
  value: AttributeValue;
  /** Object keys of the matching documents the caller may see. */
  objectKeys: ReadonlySet<string>;
  /** True when more pages were available than `MAX_LOOKUP_PAGES` read. */
  truncated: boolean;
}

interface LookupPage {
  documents?: ({ ObjectKey: string } | null)[] | null;
  nextToken?: string | null;
}

/**
 * The document list's attribute filter (#1851), over the lookup API.
 *
 * `enabled` is whether the caller holds a group `lookupDocumentsByAttribute`
 * accepts (Admin, Author or Viewer); nothing is requested otherwise. The result
 * is only ever what the API returned for this caller, which the resolver has
 * already filtered to the caller's configuration scope, so the filter can narrow
 * the list and never widen it.
 */
const useAttributeLookup = (enabled: boolean) => {
  const [indexedKeys, setIndexedKeys] = useState<string[]>([]);
  const [keysLoading, setKeysLoading] = useState(false);
  const [keysFailed, setKeysFailed] = useState(false);
  const [result, setResult] = useState<AttributeLookupResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  // Only the latest lookup may set the result: a slower, earlier one must not
  // overwrite the filter the user asked for after it.
  const generation = useRef(0);

  const loadKeys = useCallback(async () => {
    if (!enabled) return;
    setKeysLoading(true);
    setKeysFailed(false);
    try {
      const response = await generateClient().graphql({ query: listIndexedAttributeKeys });
      const keys = (response.data.listIndexedAttributeKeys?.keys ?? []).filter((k): k is string => !!k);
      setIndexedKeys([...keys].sort());
    } catch (err) {
      logger.error('Error loading the indexed attribute keys', err);
      setKeysFailed(true);
      setIndexedKeys([]);
    } finally {
      setKeysLoading(false);
    }
  }, [enabled]);

  useEffect(() => {
    loadKeys();
  }, [loadKeys]);

  const lookup = useCallback(
    async (key: string, value: AttributeValue): Promise<void> => {
      if (!enabled) return;
      const run = ++generation.current;
      setLoading(true);
      setFailed(false);
      try {
        const client = generateClient();
        const found = new Set<string>();
        let nextToken: string | null | undefined;
        let pages = 0;
        do {
          const response = await client.graphql({
            query: lookupDocumentsByAttribute,
            variables: { key, value: JSON.stringify(value), limit: LOOKUP_PAGE_SIZE, nextToken: nextToken ?? undefined },
          });
          const page = (response.data.lookupDocumentsByAttribute ?? {}) as LookupPage;
          (page.documents ?? []).forEach((d) => {
            if (d?.ObjectKey) found.add(d.ObjectKey);
          });
          nextToken = page.nextToken;
          pages += 1;
        } while (nextToken && pages < MAX_LOOKUP_PAGES);
        if (run !== generation.current) return;
        setResult({ key, value, objectKeys: found, truncated: !!nextToken });
      } catch (err) {
        if (run !== generation.current) return;
        // The value is document data: logged by key only.
        logger.error(`Error looking documents up by attribute ${key}`, err instanceof Error ? err.name : 'error');
        setFailed(true);
        setResult(null);
      } finally {
        if (run === generation.current) setLoading(false);
      }
    },
    [enabled],
  );

  const clear = useCallback(() => {
    generation.current += 1;
    setResult(null);
    setFailed(false);
    setLoading(false);
  }, []);

  return { indexedKeys, keysLoading, keysFailed, loadKeys, result, loading, failed, lookup, clear };
};

export default useAttributeLookup;
