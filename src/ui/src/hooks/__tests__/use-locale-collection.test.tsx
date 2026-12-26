// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * `useLocaleCollection` sorts a `sortingField` column's text in the UI's language.
 *
 * Cloudscape's `useCollection` compares such a column with `localeCompare` and no locale, so it
 * collates for the browser's language. French (Canada) orders accents from the end of the word
 * ("côte" before "coté"), English from the start ("coté" before "côte"), and Korean puts Hangul
 * before Latin letters where English puts it after. Each expectation below is the UI locale's
 * own `Intl.Collator` order, so it holds whatever language the test machine runs in.
 */

import React from 'react';
import { act, renderHook } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import useLocaleCollection from '../use-locale-collection';

interface Row {
  name: string;
  count?: number;
  createdAt?: string;
}

/** A provider for `locale.current`, read on every render so a test can switch it. */
const inLocale = (locale: { current: string }) => {
  const InLocale = ({ children }: { children: React.ReactNode }): React.JSX.Element => (
    <IntlProvider locale={locale.current} defaultLocale="en">
      {children}
    </IntlProvider>
  );
  return InLocale;
};

const ACCENTED: Row[] = [{ name: 'coté' }, { name: 'côte' }, { name: 'cote' }];
const names = (rows: readonly Row[]) => rows.map((row) => row.name);
const collated = (locale: string, words: string[]) => [...words].sort(new Intl.Collator(locale).compare);

describe('useLocaleCollection', () => {
  it('sorts the default sorting column in the UI language', () => {
    const { result } = renderHook(
      () => useLocaleCollection(ACCENTED, { sorting: { defaultState: { sortingColumn: { sortingField: 'name' } } } }),
      { wrapper: inLocale({ current: 'fr-CA' }) },
    );
    expect(names(result.current.items)).toEqual(['cote', 'côte', 'coté']);
    expect(names(result.current.items)).toEqual(collated('fr-CA', names(ACCENTED)));
  });

  it('sorts a column the user clicks in the UI language, both ways', () => {
    const { result } = renderHook(() => useLocaleCollection(ACCENTED, { sorting: {} }), { wrapper: inLocale({ current: 'fr-CA' }) });
    const click = (isDescending: boolean) =>
      act(() =>
        result.current.collectionProps.onSortingChange?.(
          new CustomEvent('sortingChange', { detail: { sortingColumn: { sortingField: 'name' }, isDescending } }),
        ),
      );
    click(false);
    expect(names(result.current.items)).toEqual(['cote', 'côte', 'coté']);
    click(true);
    expect(names(result.current.items)).toEqual(['coté', 'côte', 'cote']);
    // The table still recognises its column as the sorted one: Cloudscape matches it by field.
    expect(result.current.collectionProps.sortingColumn?.sortingField).toBe('name');
  });

  it('sorts through actions.setSorting in the UI language too', () => {
    const { result } = renderHook(() => useLocaleCollection(ACCENTED, { sorting: {} }), { wrapper: inLocale({ current: 'fr-CA' }) });
    act(() => result.current.actions.setSorting({ sortingColumn: { sortingField: 'name' } }));
    expect(names(result.current.items)).toEqual(['cote', 'côte', 'coté']);
  });

  it('re-sorts a sorted table when the UI language changes', () => {
    const rows: Row[] = [{ name: 'b@example.com' }, { name: '가나@example.com' }, { name: 'a@example.com' }];
    const locale = { current: 'en' };
    const { result, rerender } = renderHook(
      () => useLocaleCollection(rows, { sorting: { defaultState: { sortingColumn: { sortingField: 'name' } } } }),
      { wrapper: inLocale(locale) },
    );
    expect(names(result.current.items)).toEqual(['a@example.com', 'b@example.com', '가나@example.com']);
    locale.current = 'ko';
    rerender();
    expect(names(result.current.items)).toEqual(['가나@example.com', 'a@example.com', 'b@example.com']);
  });

  it('keeps numbers in numeric order and timestamps in time order', () => {
    const rows: Row[] = [
      { name: 'ten', count: 10, createdAt: '2026-12-05T10:00:00.000Z' },
      { name: 'nine', count: 9, createdAt: '2026-12-05T09:59:59.999Z' },
      { name: 'hundred', count: 100, createdAt: '2025-01-01T00:00:00.000Z' },
      { name: 'none' },
    ];
    const sortedBy = (sortingField: string) =>
      renderHook(() => useLocaleCollection(rows, { sorting: { defaultState: { sortingColumn: { sortingField } } } }), {
        wrapper: inLocale({ current: 'fr-CA' }),
      }).result.current.items;
    // A missing value counts as '', which sorts first, as the collection hook does.
    expect(names(sortedBy('count'))).toEqual(['none', 'nine', 'ten', 'hundred']);
    expect(names(sortedBy('createdAt'))).toEqual(['none', 'hundred', 'nine', 'ten']);
  });

  it("leaves a column's own comparator alone", () => {
    const byLength = (a: Row, b: Row) => a.name.length - b.name.length;
    const rows: Row[] = [{ name: 'ccc' }, { name: 'a' }, { name: 'bb' }];
    const { result } = renderHook(
      () =>
        useLocaleCollection(rows, { sorting: { defaultState: { sortingColumn: { sortingField: 'name', sortingComparator: byLength } } } }),
      { wrapper: inLocale({ current: 'fr-CA' }) },
    );
    expect(names(result.current.items)).toEqual(['a', 'bb', 'ccc']);
    expect(result.current.collectionProps.sortingColumn?.sortingComparator).toBe(byLength);
  });

  it("drops a column's own comparator on a language switch, back to the default sort", () => {
    // The comparator in the sorting state was built for the language its header was clicked in.
    const rows: Row[] = [
      { name: 'b', count: 1 },
      { name: 'a', count: 3 },
      { name: 'c', count: 2 },
    ];
    const byCount = (a: Row, b: Row) => (a.count ?? 0) - (b.count ?? 0);
    const locale = { current: 'en' };
    const { result, rerender } = renderHook(
      () => useLocaleCollection(rows, { sorting: { defaultState: { sortingColumn: { sortingField: 'name' } } } }),
      { wrapper: inLocale(locale) },
    );
    act(() => result.current.actions.setSorting({ sortingColumn: { sortingComparator: byCount } }));
    expect(names(result.current.items)).toEqual(['b', 'c', 'a']);
    locale.current = 'fr-CA';
    rerender();
    expect(names(result.current.items)).toEqual(['a', 'b', 'c']);
    expect(result.current.collectionProps.sortingColumn?.sortingField).toBe('name');
  });

  it("drops a column's own comparator on a language switch, back to no sort when there is no default", () => {
    const rows: Row[] = [
      { name: 'b', count: 1 },
      { name: 'a', count: 3 },
      { name: 'c', count: 2 },
    ];
    const byCount = (a: Row, b: Row) => (a.count ?? 0) - (b.count ?? 0);
    const locale = { current: 'en' };
    const { result, rerender } = renderHook(() => useLocaleCollection(rows, { sorting: {} }), { wrapper: inLocale(locale) });
    act(() =>
      result.current.collectionProps.onSortingChange?.(
        new CustomEvent('sortingChange', { detail: { sortingColumn: { sortingComparator: byCount } } }),
      ),
    );
    expect(names(result.current.items)).toEqual(['b', 'c', 'a']);
    rerender();
    // No switch, no change.
    expect(names(result.current.items)).toEqual(['b', 'c', 'a']);
    locale.current = 'ko';
    rerender();
    expect(names(result.current.items)).toEqual(['b', 'a', 'c']);
    expect(result.current.collectionProps.sortingColumn).toBeUndefined();
  });

  it('passes a collection without sorting through untouched', () => {
    const { result } = renderHook(() => useLocaleCollection(ACCENTED, { pagination: { pageSize: 2 } }), {
      wrapper: inLocale({ current: 'fr-CA' }),
    });
    expect(names(result.current.items)).toEqual(['coté', 'côte']);
    expect(result.current.collectionProps.onSortingChange).toBeUndefined();
  });
});
