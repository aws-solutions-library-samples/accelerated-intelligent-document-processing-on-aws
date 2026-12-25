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
 * A language switch while a table is sorted: a column this hook gave a comparator stays sorted
 * and re-sorts for the new language on the next render, since its comparator reads the current
 * collator. A column with its own comparator cannot: the comparator in the sorting state is the
 * one from the render in which its header was clicked, built from the previous language's
 * labels, and this hook never sees the current column definitions. So the table returns to its
 * default sorting state, taken from the current render, or to no sorting if it has none, rather
 * than keep an order its cells no longer read in.
 *
 * Use it in place of `useCollection` for every table; ESLint refuses a direct import of
 * `useCollection` outside this file.
 */
import { useCallback, useEffect, useMemo, useRef } from 'react';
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
  // The comparators this hook made, which follow a language switch; any other was built for one.
  const ownComparators = useRef(new WeakSet<(a: T, b: T) => number>());

  const withLocale = useCallback(<C extends SortingColumn<T> | undefined>(column: C): C => {
    if (!column || column.sortingComparator || !column.sortingField) return column;
    const field = column.sortingField;
    const sortingComparator = (a: T, b: T) =>
      compareValues(collatorRef.current, (a as Record<string, unknown>)[field], (b as Record<string, unknown>)[field]);
    ownComparators.current.add(sortingComparator);
    return { ...column, sortingComparator };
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

  const sortedComparator = result.collectionProps.sortingColumn?.sortingComparator;
  const previousLocale = useRef(locale);
  useEffect(() => {
    if (previousLocale.current === locale) return;
    previousLocale.current = locale;
    if (!sortedComparator || ownComparators.current.has(sortedComparator)) return;
    if (defaultState) {
      setLocaleSorting(defaultState);
      return;
    }
    // The collection stores whatever state it is given and reads it with optional chaining, so
    // an empty state is "not sorted"; its type only admits a column. Internal behaviour rather
    // than API, so the hook test "back to no sort when there is no default" pins it.
    setSorting(null as unknown as SortingState<T>);
  }, [locale]);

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
