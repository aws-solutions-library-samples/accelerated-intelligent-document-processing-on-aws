// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * `useCollection`, sorting text in the UI's language.
 *
 * Cloudscape's `useCollection` sorts a column that names only a `sortingField` with
 * `String.prototype.localeCompare` and no locale, which collates for the browser's language
 * rather than the one the user chose in the UI (French (Canada) orders accents differently from
 * English, for one). This hook takes the same arguments and returns the same result, and gives
 * every such column a comparator that collates strings for `intl.locale` instead, through
 * `compareValues`, which keeps numbers in numeric order. A column that carries its own
 * `sortingComparator` is left alone.
 *
 * Use it in place of `useCollection` for every table; ESLint refuses a direct import of
 * `useCollection` outside this file.
 */
import { useCallback, useMemo, useRef } from 'react';
import { useIntl } from 'react-intl';
import { useCollection, type UseCollectionOptions, type UseCollectionResult } from '@cloudscape-design/collection-hooks';
import { compareValues } from '../i18n/collate';

type SortingColumn<T> = NonNullable<NonNullable<UseCollectionOptions<T>['sorting']>['defaultState']>['sortingColumn'];
type SortingState<T> = NonNullable<NonNullable<UseCollectionOptions<T>['sorting']>['defaultState']>;

const useLocaleCollection = <T>(allItems: ReadonlyArray<T>, options: UseCollectionOptions<T>): UseCollectionResult<T> => {
  const { locale } = useIntl();
  // Read at comparison time, so a language switch re-sorts a sorted table on the next render
  // (the collection hook sorts on every render) without the user clicking the header again.
  const collator = useMemo(() => new Intl.Collator(locale), [locale]);
  const collatorRef = useRef(collator);
  collatorRef.current = collator;

  const withLocale = useCallback(<C extends SortingColumn<T> | undefined>(column: C): C => {
    if (!column || column.sortingComparator || !column.sortingField) return column;
    const field = column.sortingField;
    return {
      ...column,
      sortingComparator: (a: T, b: T) =>
        compareValues(collatorRef.current, (a as Record<string, unknown>)[field], (b as Record<string, unknown>)[field]),
    };
  }, []);

  const defaultState = options.sorting?.defaultState;
  const result = useCollection(allItems, {
    ...options,
    sorting: options.sorting && {
      ...options.sorting,
      defaultState: defaultState && { ...defaultState, sortingColumn: withLocale(defaultState.sortingColumn) },
    },
  });

  const { setSorting } = result.actions;
  const setLocaleSorting = useCallback(
    (state: SortingState<T>) => setSorting({ ...state, sortingColumn: withLocale(state.sortingColumn) }),
    [setSorting, withLocale],
  );

  if (!options.sorting) return result;
  return {
    ...result,
    actions: { ...result.actions, setSorting: setLocaleSorting },
    collectionProps: {
      ...result.collectionProps,
      onSortingChange: ({ detail }) => setLocaleSorting(detail),
    },
  };
};

export default useLocaleCollection;
